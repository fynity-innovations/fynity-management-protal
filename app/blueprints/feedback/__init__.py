"""Feedback forms (admins): build, share the link, see statistics and responses, share a summary with trainers."""
from __future__ import annotations

import csv
import io
import uuid

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select

from app.blueprints.auth.forms import EmptyForm
from app.extensions import db
from app.models import Employee, Engagement, FeedbackForm, FeedbackShare
from app.security.decorators import require_admin
from app.services import feedback as svc
from app.utils.params import as_date

bp = Blueprint("feedback", __name__, url_prefix="/feedback")
bp.before_request(require_admin)


def _form_or_404(form_id) -> FeedbackForm:
    f = db.session.get(FeedbackForm, form_id)
    if f is None:
        abort(404)
    return f


def _choices():
    engs = db.session.scalars(select(Engagement).where(Engagement.deleted_at.is_(None))
                              .order_by(Engagement.type, Engagement.start_date.desc().nullslast())).all()
    people = db.session.scalars(select(Employee).where(Employee.deleted_at.is_(None), Employee.status == "active")
                                .order_by(Employee.full_name)).all()
    return engs, people


def public_url(f: FeedbackForm) -> str:
    from app.utils.params import absolute_url
    return absolute_url("public.feedback_form", token=f.token)


@bp.get("/")
def index():
    status = request.args.get("status", "")
    target = request.args.get("target", "")
    q = select(FeedbackForm)
    if status in ("open", "closed", "draft"):
        q = q.where(FeedbackForm.status == status)
    if target in svc.TARGET_LABELS:
        q = q.where(FeedbackForm.target_type == target)
    forms = db.session.scalars(q.order_by(FeedbackForm.created_at.desc())).all()
    counts = svc.response_counts()
    cards = []
    for f in forms:
        stats = svc.summary(f, numeric_only=True) if counts.get(f.id) else {"count": 0, "overall": None}
        cards.append({"form": f, "about": svc.about(f), "count": counts.get(f.id, 0), "overall": stats["overall"],
                      "url": public_url(f), "open": svc.is_open(f), "shared": len(svc.shares(f))})
    return render_template("feedback/index.html", cards=cards, f={"status": status, "target": target},
                           targets=svc.TARGET_LABELS, total=sum(counts.values()))


@bp.route("/new", methods=["GET", "POST"])
@bp.route("/<uuid:form_id>/edit", methods=["GET", "POST"])
def edit(form_id: uuid.UUID | None = None):
    form = _form_or_404(form_id) if form_id else None
    if form is None and request.method == "GET" and request.args.get("target_type") not in svc.TARGET_LABELS:
        return render_template("feedback/edit.html", chooser=True, form=None)
    target = request.values.get("target_type") or (form.target_type if form else "trainer")
    audience = request.values.get("audience") or (form.audience if form else ("clients" if target in ("project", "company") else "students"))
    if target not in svc.TARGET_LABELS:
        target = "trainer"
    if request.method == "POST":
        if not EmptyForm().validate_on_submit():
            abort(400)
        data = {"title": request.form.get("title", ""), "intro": request.form.get("intro", ""),
                "target_type": target, "audience": audience if audience in svc.AUDIENCE_LABELS else "students",
                "identity": request.form.get("identity") if request.form.get("identity") in svc.IDENTITY_LABELS else "optional",
                "closes_on": as_date(request.form.get("closes_on")), "thank_you": request.form.get("thank_you", ""),
                "engagement_id": svc._as_uuid(request.form.get("engagement_id")),
                "employee_id": svc._as_uuid(request.form.get("employee_id"))}
        if form is None:
            data["status"] = "open"
        rows = svc.parse_question_rows(request.form)
        try:
            saved = svc.save_form(form, data, rows, current_user)
        except svc.FeedbackError as exc:
            db.session.rollback()
            flash(str(exc), "error")
            questions = [r for r in rows if not r.get("delete")]
            values = data
        else:
            db.session.commit()
            flash("Form saved. Share the link below with your " + svc.AUDIENCE_LABELS[saved.audience].lower() + ".",
                  "success")
            return redirect(url_for("feedback.results", form_id=saved.id, tab="share" if form is None else "summary"))
    else:
        values = {"title": form.title if form else "", "intro": form.intro if form else "",
                  "identity": form.identity if form else "optional", "closes_on": form.closes_on if form else None,
                  "thank_you": form.thank_you if form else "",
                  "engagement_id": (form.engagement_id if form else svc._as_uuid(request.args.get("engagement_id"))),
                  "employee_id": (form.employee_id if form else svc._as_uuid(request.args.get("employee_id")))}
        if form is not None and request.args.get("target_type") in (None, form.target_type):
            questions = [{"id": str(q.id), "label": q.label, "kind": q.kind, "help": q.help, "required": q.required,
                          "options": q.options, "is_overall": q.is_overall} for q in svc.questions(form)]
        else:
            questions = svc.default_questions(target, audience)
    engs, people = _choices()
    return render_template("feedback/edit.html", form=form, values=values, questions=questions, target=target,
                           audience=audience, engs=engs, people=people, targets=svc.TARGET_LABELS,
                           audiences=svc.AUDIENCE_LABELS, kinds=svc.KIND_LABELS, identities=svc.IDENTITY_LABELS,
                           empty=EmptyForm(), chooser=False)


@bp.get("/<uuid:form_id>")
def results(form_id: uuid.UUID):
    form = _form_or_404(form_id)
    tab = request.args.get("tab") if request.args.get("tab") in ("summary", "responses", "share") else "summary"
    rows = svc.responses(form)
    ctx = dict(form=form, tab=tab, rows=rows, stats=svc.summary(form, rows), about=svc.about(form),
               url=public_url(form), is_open=svc.is_open(form), empty=EmptyForm(),
               qs=svc.questions(form, include_archived=True), audiences=svc.AUDIENCE_LABELS)
    if tab == "share":
        ctx["candidates"] = svc.share_candidates(form)
        ctx["shares"] = svc.shares(form)
        ctx["names"] = dict(db.session.execute(select(Employee.id, Employee.full_name)).all())
        ctx["people"] = _choices()[1]
        ctx["shared_preview"] = svc.summary(form, rows, numeric_only=True)
        ctx["share_emps"] = {s.employee_id: db.session.get(Employee, s.employee_id) for s in ctx["shares"]}
    return render_template("feedback/results.html", **ctx)


@bp.post("/<uuid:form_id>/status")
def status(form_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    form = _form_or_404(form_id)
    svc.set_status(form, request.form.get("status", ""), current_user)
    db.session.commit()
    flash("The form is now " + ("accepting responses." if form.status == "open" else "closed."), "success")
    return redirect(url_for("feedback.results", form_id=form.id))


@bp.post("/<uuid:form_id>/share")
def share(form_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    form = _form_or_404(form_id)
    ids = request.form.getlist("employee_ids")
    n = svc.share(form, ids, request.form.get("note"), current_user)
    db.session.commit()
    flash(f"Summary shared with {n} {'person' if n == 1 else 'people'}." if n else "Pick at least one person.",
          "success" if n else "error")
    return redirect(url_for("feedback.results", form_id=form.id, tab="share"))


@bp.post("/<uuid:form_id>/share/<uuid:share_id>/revoke")
def revoke(form_id: uuid.UUID, share_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    s = db.session.get(FeedbackShare, share_id)
    if s is None or s.form_id != form_id:
        abort(404)
    svc.revoke(s, current_user)
    db.session.commit()
    flash("No longer shared.", "success")
    return redirect(url_for("feedback.results", form_id=form_id, tab="share"))


@bp.get("/<uuid:form_id>/export.csv")
def export(form_id: uuid.UUID):
    """Every response with every answer (Excel or CSV)."""
    from flask_login import current_user
    from app.services import exports
    form = _form_or_404(form_id)
    qs = svc.questions(form, include_archived=True)
    cols = [("Submitted", "datetime"), ("Name", "text"), ("Email", "text")] + [
        (q.label + (" (removed)" if q.archived_at else ""), "number" if q.kind in ("rating", "scale10") else "text")
        for q in qs]
    out = []
    for r in svc.responses(form):
        row = [r.submitted_at, r.name, r.email]
        for q in qs:
            v = r.answers.get(str(q.id))
            row.append(", ".join(v) if isinstance(v, list) else v)
        out.append(row)
    return exports.respond(f"feedback-{form.token}", cols, out, request.args.get("export") or "csv",
                           actor=current_user, module="feedback")
