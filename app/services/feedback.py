"""Feedback forms: about a trainer, a workshop / program / project / event, or Fynity itself.

Admins build the form (questions are fully editable), share the public link with students / clients, and see
Google-Forms-style statistics. An admin can then approve a short summary (overall ratings + a note, never the raw
answers or who wrote them) and share it with the trainer / employee, who sees it under “My feedback”.
"""
from __future__ import annotations

import hashlib
import secrets
import uuid
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal

from flask import current_app
from sqlalchemy import func, select

from app.extensions import db
from app.models import (Employee, Engagement, EngagementMember, FeedbackForm, FeedbackQuestion, FeedbackResponse,
                        FeedbackShare)
from app.services import audit
from app.utils.dates import today_ist

TARGET_LABELS = {"trainer": "A trainer", "workshop": "A workshop", "program": "A program", "project": "A project",
                 "event": "An event", "company": "Fynity Innovations (overall)"}
AUDIENCE_LABELS = {"students": "Students / participants", "clients": "Clients", "trainers": "Trainers",
                   "staff": "Our team", "others": "Others"}
KIND_LABELS = {"rating": "Star rating (1–5)", "scale10": "Scale 1–10", "text": "Short answer", "paragraph": "Paragraph",
               "choice": "Multiple choice (one)", "checkboxes": "Checkboxes (many)", "yesno": "Yes / No"}
IDENTITY_LABELS = {"optional": "Name optional", "required": "Name & email required", "anonymous": "Anonymous"}
CHOICE_KINDS = ("choice", "checkboxes")
NUMERIC_KINDS = ("rating", "scale10")


class FeedbackError(ValueError):
    pass


def _q(kind, label, required=True, overall=False, options=None, help=None):
    return {"kind": kind, "label": label, "required": required, "is_overall": overall, "options": options or [],
            "help": help}


def default_questions(target: str, audience: str) -> list[dict]:
    if target == "trainer":
        return [_q("rating", "Overall, how would you rate the trainer?", overall=True),
                _q("rating", "Subject knowledge"), _q("rating", "Explains concepts clearly"),
                _q("rating", "Interaction & doubt clearing"), _q("rating", "Punctuality & preparation"),
                _q("yesno", "Would you like to learn from this trainer again?"),
                _q("paragraph", "What did you like most?", required=False),
                _q("paragraph", "What could be improved?", required=False)]
    if target in ("project", "company") or audience == "clients":
        return [_q("rating", "Overall satisfaction with Fynity Innovations", overall=True),
                _q("rating", "Quality of work / delivery"), _q("rating", "Communication & responsiveness"),
                _q("rating", "Timeliness"), _q("rating", "Value for money"),
                _q("scale10", "How likely are you to recommend us to others? (1–10)"),
                _q("yesno", "Would you work with us again?"),
                _q("paragraph", "Comments or suggestions", required=False)]
    return [_q("rating", "Overall, how would you rate this " + (target if target != "company" else "session") + "?",
               overall=True),
            _q("rating", "Content & topics covered"), _q("rating", "Hands-on / practical sessions"),
            _q("rating", "Trainer"), _q("rating", "Arrangements & organisation"),
            _q("choice", "How useful will this be for your career?",
               options=["Very useful", "Useful", "Somewhat useful", "Not useful"]),
            _q("paragraph", "What did you like most?", required=False),
            _q("paragraph", "What could be improved?", required=False)]


# ------------------------------------------------------------------ build / edit

def parse_question_rows(form) -> list[dict]:
    """Question rows posted by the builder (q-<i>-label …), in the order they appear on the page."""
    order = []
    for key in form.keys():
        if key.startswith("q-") and key.endswith("-label"):
            order.append(key[2:-6])
    overall = form.get("overall")
    rows = []
    for i in order:
        if form.get(f"q-{i}-delete") == "1":
            rows.append({"id": form.get(f"q-{i}-id") or None, "delete": True})
            continue
        label = (form.get(f"q-{i}-label") or "").strip()
        if not label:
            continue
        kind = form.get(f"q-{i}-kind") or "rating"
        options = [o.strip() for o in (form.get(f"q-{i}-options") or "").splitlines() if o.strip()]
        rows.append({"id": form.get(f"q-{i}-id") or None, "label": label[:300], "kind": kind,
                     "help": (form.get(f"q-{i}-help") or "").strip()[:300] or None,
                     "required": form.get(f"q-{i}-required") == "y", "options": options[:20],
                     "is_overall": overall == i and kind in NUMERIC_KINDS})
    return rows


def _check_target(data: dict) -> None:
    t = data["target_type"]
    if t not in TARGET_LABELS:
        raise FeedbackError("Choose what the feedback is about.")
    if t == "trainer" and not data.get("employee_id"):
        raise FeedbackError("Choose the trainer this feedback is about.")
    if t in ("workshop", "program", "project", "event"):
        eng = db.session.get(Engagement, data.get("engagement_id")) if data.get("engagement_id") else None
        if eng is None or eng.type != t:
            raise FeedbackError(f"Choose which {t} this feedback is about.")
    if t == "company":
        data["engagement_id"] = data["engagement_id"] if data.get("engagement_id") else None


def save_form(form: FeedbackForm | None, data: dict, rows: list[dict], actor) -> FeedbackForm:
    if not (data.get("title") or "").strip():
        raise FeedbackError("Give the form a title.")
    _check_target(data)
    live = [r for r in rows if not r.get("delete")]
    if not live:
        raise FeedbackError("Add at least one question.")
    for r in live:
        if r["kind"] not in KIND_LABELS:
            raise FeedbackError("Unknown question type.")
        if r["kind"] in CHOICE_KINDS and len(r["options"]) < 2:
            raise FeedbackError(f"“{r['label']}” needs at least two options (one per line).")
    if not any(r["is_overall"] for r in live):
        first = next((r for r in live if r["kind"] in NUMERIC_KINDS), None)
        if first:
            first["is_overall"] = True

    creating = form is None
    if creating:
        form = FeedbackForm(token=secrets.token_urlsafe(9), created_by=actor.id)
        db.session.add(form)
    for k in ("title", "intro", "target_type", "audience", "identity", "closes_on", "thank_you", "status"):
        if k in data:
            v = data[k]
            setattr(form, k, (v.strip() or None) if isinstance(v, str) and k not in ("target_type", "audience",
                                                                                       "identity", "status") else v)
    form.engagement_id = data.get("engagement_id") or None
    form.employee_id = data.get("employee_id") if data["target_type"] == "trainer" or data.get("employee_id") else None
    form.updated_by = actor.id
    db.session.flush()

    existing = {q.id: q for q in db.session.scalars(select(FeedbackQuestion).where(FeedbackQuestion.form_id == form.id))}
    answered = _answered_ids(form.id)
    keep = set()
    pos = 0
    for r in rows:
        qid = _as_uuid(r.get("id"))
        q = existing.get(qid) if qid else None
        if r.get("delete"):
            if q is not None:
                if str(q.id) in answered:
                    q.archived_at = datetime.now(timezone.utc)
                else:
                    db.session.delete(q)
                keep.add(q.id)
            continue
        if q is None:
            q = FeedbackQuestion(form_id=form.id)
            db.session.add(q)
        pos += 1
        q.position, q.kind, q.label, q.help = pos, r["kind"], r["label"], r["help"]
        q.required, q.options, q.is_overall, q.archived_at = r["required"], r["options"], r["is_overall"], None
        db.session.flush()
        keep.add(q.id)
    for qid, q in existing.items():           # rows missing from the post entirely
        if qid not in keep:
            if str(qid) in answered:
                q.archived_at = datetime.now(timezone.utc)
            else:
                db.session.delete(q)
    audit.record("create" if creating else "update", "feedback_form", form.id, module="feedback", actor=actor,
                 new={"title": form.title, "questions": len(live)})
    return form


def _as_uuid(v):
    try:
        return uuid.UUID(str(v)) if v else None
    except ValueError:
        return None


def _answered_ids(form_id) -> set[str]:
    out = set()
    for ans in db.session.scalars(select(FeedbackResponse.answers).where(FeedbackResponse.form_id == form_id)):
        out.update(k for k, v in (ans or {}).items() if v not in (None, "", []))
    return out


def questions(form: FeedbackForm, include_archived: bool = False) -> list[FeedbackQuestion]:
    q = select(FeedbackQuestion).where(FeedbackQuestion.form_id == form.id)
    if not include_archived:
        q = q.where(FeedbackQuestion.archived_at.is_(None))
    return db.session.scalars(q.order_by(FeedbackQuestion.position)).all()


def is_open(form: FeedbackForm) -> bool:
    return form.status == "open" and (form.closes_on is None or form.closes_on >= today_ist())


def set_status(form: FeedbackForm, status: str, actor) -> None:
    if status not in ("open", "closed", "draft"):
        raise FeedbackError("Unknown status.")
    form.status, form.updated_by = status, actor.id
    audit.record("status", "feedback_form", form.id, module="feedback", actor=actor, new={"status": status})


# ------------------------------------------------------------------ public submission

def submit(form: FeedbackForm, posted, remote_addr: str | None) -> tuple[FeedbackResponse | None, dict]:
    """Validate and store one response. Returns (response, errors)."""
    errors: dict[str, str] = {}
    answers: dict[str, object] = {}
    name = (posted.get("respondent_name") or "").strip()[:120] or None
    email = (posted.get("respondent_email") or "").strip()[:254] or None
    if form.identity == "required":
        if not name:
            errors["respondent_name"] = "Please enter your name."
        if not email or "@" not in email:
            errors["respondent_email"] = "Please enter a valid email."
    if form.identity == "anonymous":
        name = email = None
    for q in questions(form):
        key = f"a-{q.id}"
        if q.kind == "checkboxes":
            val = [v for v in posted.getlist(key) if v in q.options]
        else:
            val = (posted.get(key) or "").strip()
            if q.kind == "rating":
                val = int(val) if val.isdigit() and 1 <= int(val) <= 5 else ""
            elif q.kind == "scale10":
                val = int(val) if val.isdigit() and 1 <= int(val) <= 10 else ""
            elif q.kind == "choice":
                val = val if val in q.options else ""
            elif q.kind == "yesno":
                val = val if val in ("yes", "no") else ""
            else:
                val = val[:4000 if q.kind == "paragraph" else 300]
        if q.required and val in ("", []):
            errors[key] = "This question is required."
        if val not in ("", []):
            answers[str(q.id)] = val
    if errors:
        return None, errors
    ip_hash = None
    if remote_addr:
        ip_hash = hashlib.sha256((current_app.config.get("SECRET_KEY", "") + remote_addr).encode()).hexdigest()[:32]
    r = FeedbackResponse(form_id=form.id, name=name, email=email, answers=answers, ip_hash=ip_hash)
    db.session.add(r)
    db.session.flush()
    return r, {}


# ------------------------------------------------------------------ statistics

def responses(form: FeedbackForm) -> list[FeedbackResponse]:
    return db.session.scalars(select(FeedbackResponse).where(FeedbackResponse.form_id == form.id)
                              .order_by(FeedbackResponse.submitted_at.desc())).all()


def response_counts() -> dict:
    return dict(db.session.execute(select(FeedbackResponse.form_id, func.count())
                                   .group_by(FeedbackResponse.form_id)).all())


def _avg(nums) -> Decimal | None:
    return (Decimal(sum(nums)) / len(nums)).quantize(Decimal("0.01")) if nums else None


def summary(form: FeedbackForm, rows: list[FeedbackResponse] | None = None, numeric_only: bool = False) -> dict:
    """Per-question statistics. numeric_only → only ratings / scales / yes-no (what gets shared)."""
    rows = responses(form) if rows is None else rows
    out = []
    overall = None
    for q in questions(form):
        vals = [r.answers.get(str(q.id)) for r in rows if r.answers.get(str(q.id)) not in (None, "", [])]
        item = {"q": q, "answered": len(vals)}
        if q.kind in NUMERIC_KINDS:
            top = 5 if q.kind == "rating" else 10
            nums = [int(v) for v in vals if str(v).isdigit()]
            c = Counter(nums)
            item.update(avg=_avg(nums), top=top, dist=[(n, c.get(n, 0)) for n in range(top, 0, -1)],
                        max_count=max(c.values()) if c else 0)
            if q.is_overall:
                overall = item
        elif q.kind == "yesno":
            c = Counter(vals)
            item.update(yes=c.get("yes", 0), no=c.get("no", 0),
                        yes_pct=round(c.get("yes", 0) * 100 / len(vals)) if vals else None)
        elif q.kind in CHOICE_KINDS:
            if numeric_only:
                continue
            c = Counter(v for val in vals for v in (val if isinstance(val, list) else [val]))
            item.update(options=[(o, c.get(o, 0)) for o in q.options], max_count=max(c.values()) if c else 0)
        else:
            if numeric_only:
                continue
            item.update(texts=[(r, r.answers.get(str(q.id))) for r in rows if r.answers.get(str(q.id))])
        out.append(item)
    return {"count": len(rows), "items": out, "overall": overall,
            "last": rows[0].submitted_at if rows else None}


# ------------------------------------------------------------------ sharing with the trainer / employee

def share_candidates(form: FeedbackForm) -> list[Employee]:
    ids = []
    if form.employee_id:
        ids.append(form.employee_id)
    if form.engagement_id:
        ids += list(db.session.scalars(select(EngagementMember.employee_id).where(
            EngagementMember.engagement_id == form.engagement_id, EngagementMember.removed_at.is_(None),
            EngagementMember.role.in_(("trainer", "coordinator", "manager")))))
    seen, out = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            e = db.session.get(Employee, i)
            if e is not None and e.deleted_at is None:
                out.append(e)
    return out


def shares(form: FeedbackForm) -> list[FeedbackShare]:
    return db.session.scalars(select(FeedbackShare).where(FeedbackShare.form_id == form.id,
                                                          FeedbackShare.revoked_at.is_(None))).all()


def share(form: FeedbackForm, employee_ids: list, note: str | None, actor) -> int:
    n = 0
    for eid in employee_ids:
        eid = _as_uuid(eid)
        if eid is None or db.session.get(Employee, eid) is None:
            continue
        s = db.session.scalar(select(FeedbackShare).where(FeedbackShare.form_id == form.id,
                                                          FeedbackShare.employee_id == eid,
                                                          FeedbackShare.revoked_at.is_(None)))
        if s is None:
            s = FeedbackShare(form_id=form.id, employee_id=eid, shared_by=actor.id)
            db.session.add(s)
        s.note = (note or "").strip()[:2000] or None
        n += 1
    if n:
        db.session.flush()
        audit.record("share", "feedback_form", form.id, module="feedback", actor=actor,
                     new={"employees": [str(e) for e in employee_ids]})
        from app.services import notify
        for eid in employee_ids:
            emp = db.session.get(Employee, _as_uuid(eid)) if _as_uuid(eid) else None
            if emp is not None and emp.user_id:
                try:
                    notify.notify([emp.user_id], "feedback", "New feedback shared with you",
                                  f"A feedback summary for “{form.title}” is ready to view.", link="/me/feedback",
                                  entity_type="feedback_form", entity_id=form.id)
                except Exception:                      # notifications must never block sharing
                    pass
    return n


def revoke(s: FeedbackShare, actor) -> None:
    s.revoked_at = datetime.now(timezone.utc)
    audit.record("unshare", "feedback_form", s.form_id, module="feedback", actor=actor,
                 old={"employee_id": str(s.employee_id)})


def shared_with(emp: Employee) -> list[dict]:
    out = []
    for s in db.session.scalars(select(FeedbackShare).where(FeedbackShare.employee_id == emp.id,
                                                            FeedbackShare.revoked_at.is_(None))
                                .order_by(FeedbackShare.created_at.desc())):
        form = db.session.get(FeedbackForm, s.form_id)
        out.append({"share": s, "form": form, "about": about(form), "stats": summary(form, numeric_only=True)})
    return out


def about(form: FeedbackForm) -> str:
    if form.target_type == "trainer" and form.employee_id:
        e = db.session.get(Employee, form.employee_id)
        return f"Trainer · {e.full_name}" if e else "Trainer"
    if form.engagement_id:
        e = db.session.get(Engagement, form.engagement_id)
        return f"{e.type.title()} · {e.title}" if e else form.target_type.title()
    return TARGET_LABELS.get(form.target_type, form.target_type)
