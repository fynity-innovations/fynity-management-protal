"""Student registration forms, submissions (FYN-26-2801 IDs) and certificates."""
from __future__ import annotations

import io
import re
import secrets
from datetime import date, datetime, timezone

from sqlalchemy import func, select

from app.extensions import db
from app.models import Certificate, RegForm, RegSubmission
from app.services import audit
from app.services.numbering import ensure_at_least, next_number
from app.services.storage import IMAGE_TYPES, StorageError, save_upload
from app.utils.dates import today_ist

FIELD_TYPES = {"text": "Short text", "textarea": "Paragraph", "email": "Email", "phone": "Phone (10 digits)",
               "number": "Number", "date": "Date", "url": "Link (URL)", "select": "Dropdown", "yesno": "Yes / No",
               "image": "Image upload", "document": "PDF upload"}
PURPOSE_LABELS = {"workshop": "Workshop", "event": "Event", "program": "Program", "bootcamp": "Bootcamp",
                  "internship": "Internship", "other": "Other"}
CERT_TYPE_LABELS = {"participation": "Participation", "completion": "Completion", "merit": "Merit",
                    "excellence": "Excellence", "internship": "Internship"}
SERIES = "STUDENT_REG"
FIRST_SERIAL = 2801
LOCKED_KEYS = {"full_name"}                     # every form needs the student's name (it goes on the certificate)
PHONE_RE = re.compile(r"^[6-9]\d{9}$")
NAME_KEYS = {"full_name", "emergency_name", "emergency_relation"}   # letters only


class StudentError(ValueError):
    pass


def _f(key, label, type_="text", required=True, options=None, help=None):
    return {"key": key, "label": label, "type": type_, "required": required, "options": options or [], "help": help}


DEFAULT_FIELDS = [
    _f("email", "Email Address", "email"),
    _f("full_name", "Full Name (as per Aadhaar)"),
    _f("phone", "Phone Number", "phone"),
    _f("whatsapp", "Whatsapp Number", "phone"),
    _f("dob", "Date of Birth", "date"),
    _f("gender", "Gender", "select", options=["Male", "Female", "Other"]),
    _f("blood_group", "Blood Group", "select", options=["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"]),
    _f("aadhaar", "Aadhaar number (optional)", required=False),
    _f("photo", "Passport size photo (optional)", "image", required=False),
    _f("address", "House No. & Address", "textarea"),
    _f("city", "Village / Town / City Name"),
    _f("district", "District"),
    _f("state", "State"),
    _f("pincode", "PIN Code"),
    _f("emergency_name", "Emergency Contact Name"),
    _f("emergency_relation", "Emergency Contact Relationship"),
    _f("emergency_phone", "Emergency Contact Number", "phone"),
    _f("emergency_phone_alt", "Alternate Emergency Contact Number", "phone", required=False),
    _f("disability", "Any Physical Disability?", "yesno"),
    _f("disability_details", "Any Physical Disability? (If yes, mention)", required=False),
    _f("qualification", "Highest Qualification"),
    _f("qualification_college", "Highest Qualification College Name"),
    _f("specialization", "Specialization / Stream"),
    _f("qualification_year", "Highest Qualification Passing Year", "number"),
    _f("qualification_result", "Highest Graduation Result (CGPA / Percentage)"),
    _f("inter_college", "Inter College Name"),
    _f("inter_year", "Inter Pass Out Year", "number"),
    _f("inter_result", "Inter (Percentage / CGPA)"),
    _f("ssc_year", "SSC / 10th Pass Out Year", "number"),
    _f("ssc_result", "SSC / 10th (Percentage / CGPA)"),
    _f("github", "GitHub / Portfolio URL", "url", required=False),
    _f("linkedin", "LinkedIn Profile URL", "url", required=False),
    _f("languages", "Primary Programming Languages Known"),
    _f("resume", "Upload Resume (PDF)", "document", required=False),
]


def default_fields() -> list[dict]:
    return [dict(f) for f in DEFAULT_FIELDS]


def _slug(label: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:40] or "field"
    key, n = base, 2
    while key in taken:
        key, n = f"{base}_{n}", n + 1
    return key


def parse_fields(posted) -> list[dict]:
    """Field rows from the form builder (f-<i>-label …) in page order."""
    order = [k[2:-6] for k in posted.keys() if k.startswith("f-") and k.endswith("-label")]
    out, taken = [], set()
    for i in order:
        key = (posted.get(f"f-{i}-key") or "").strip()
        if posted.get(f"f-{i}-delete") == "1" and key not in LOCKED_KEYS:
            continue
        label = (posted.get(f"f-{i}-label") or "").strip()[:200]
        if not label:
            continue
        type_ = posted.get(f"f-{i}-type") or "text"
        if type_ not in FIELD_TYPES:
            type_ = "text"
        if not key or key in taken:
            key = _slug(label, taken)
        taken.add(key)
        opts = [o.strip() for o in (posted.get(f"f-{i}-options") or "").splitlines() if o.strip()][:40]
        out.append({"key": key, "label": label, "type": type_, "required": posted.get(f"f-{i}-required") == "y"
                    or key in LOCKED_KEYS, "options": opts,
                    "help": (posted.get(f"f-{i}-help") or "").strip()[:200] or None})
    return out


def save_form(form: RegForm | None, data: dict, fields: list[dict], logo, actor) -> RegForm:
    if not (data.get("title") or "").strip():
        raise StudentError("Give the form a name, e.g. “Python workshop – NEC college”.")
    if not any(f["key"] == "full_name" for f in fields):
        fields.insert(0, _f("full_name", "Full Name (as per Aadhaar)"))
    for f in fields:
        if f["type"] == "select" and len(f["options"]) < 2:
            raise StudentError(f"“{f['label']}” is a dropdown — add at least two options (one per line).")
    if data.get("event_start") and data.get("event_end") and data["event_end"] < data["event_start"]:
        raise StudentError("Event end date is before the start date.")
    creating = form is None
    if creating:
        form = RegForm(token=secrets.token_urlsafe(9), created_by=actor.id)
        db.session.add(form)
    for k in ("title", "purpose", "college_name", "intro", "closes_on", "event_name", "event_start", "event_end",
              "department", "cert_type", "engagement_id"):
        if k in data:
            v = data[k]
            setattr(form, k, (v.strip() or None) if isinstance(v, str) and k not in ("purpose", "cert_type") else v)
    form.title = form.title or data["title"].strip()
    form.fields = fields
    form.updated_by = actor.id
    if logo is not None and getattr(logo, "filename", ""):
        f = save_upload(logo, allowed=IMAGE_TYPES, max_bytes=2 * 1024 * 1024, folder="reg-logos",
                        sensitivity="internal", actor=actor)
        form.logo_file_id = f.id
    db.session.flush()
    audit.record("create" if creating else "update", "reg_form", form.id, module="students", actor=actor,
                 new={"title": form.title, "fields": len(fields)})
    return form


def is_open(form: RegForm) -> bool:
    return form.status == "open" and (form.closes_on is None or form.closes_on >= today_ist())


# ------------------------------------------------------------------ registration numbers

def allocate_reg_no(on: date | None = None) -> str:
    """FYN-26-2801, FYN-26-2802 … — the serial restarts at 2801 every calendar year."""
    on = on or today_ist()
    ensure_at_least(SERIES, FIRST_SERIAL - 1, period=on.strftime("%y-"))
    return next_number(SERIES, on)


# ------------------------------------------------------------------ public submission

def submit(form: RegForm, posted, files) -> tuple[RegSubmission | None, dict]:
    errors: dict[str, str] = {}
    data: dict[str, object] = {}
    uploads = []
    for f in form.fields:
        key, t = f["key"], f["type"]
        if t in ("image", "document"):
            up = files.get(f"x-{key}")
            if up is not None and getattr(up, "filename", ""):
                uploads.append((key, t, up))
            elif f["required"]:
                errors[key] = "Please upload this file."
            continue
        val = (posted.get(f"x-{key}") or "").strip()
        from app.utils.validators import email_error, name_error, normalize_phone
        if t == "phone" and val:
            val = normalize_phone(val)
            if not PHONE_RE.match(val):
                errors[key] = "Enter a valid 10-digit Indian mobile number."
        elif t == "email" and val:
            err = email_error(val)
            if err:
                errors[key] = err
            val = val.lower()
        elif t == "text" and val and key in NAME_KEYS and name_error(val):
            errors[key] = name_error(val)
        elif t == "number" and val and not re.fullmatch(r"\d{1,6}(\.\d{1,2})?", val):
            errors[key] = "Enter a number."
        elif t == "date" and val:
            try:
                d = date.fromisoformat(val)
                if d > today_ist():
                    errors[key] = "This date can't be in the future."
            except ValueError:
                errors[key] = "Enter a valid date."
        elif t == "select" and val and val not in f["options"]:
            errors[key] = "Choose one of the options."
        elif t == "yesno" and val and val not in ("Yes", "No"):
            errors[key] = "Choose Yes or No."
        elif t == "url" and val and not re.match(r"^(https?://)?[\w.-]+\.[a-z]{2,}", val, re.I):
            errors[key] = "Enter a valid link."
        if f["required"] and not val:
            errors[key] = "This field is required."
        if val:
            data[key] = val[:2000]
    if errors:
        return None, errors
    for key, t, up in uploads:
        try:
            if t == "image":
                fobj = save_upload(up, allowed=IMAGE_TYPES, max_bytes=2 * 1024 * 1024, folder="students",
                                   sensitivity="confidential")
            else:
                fobj = save_upload(up, allowed={"application/pdf"}, max_bytes=5 * 1024 * 1024, folder="students",
                                   sensitivity="confidential")
        except StorageError as exc:
            errors[key] = str(exc)
            continue
        data[key] = {"file_id": str(fobj.id), "name": fobj.original_name}
    if errors:
        return None, errors
    name = str(data.get("full_name", "")).strip()
    sub = RegSubmission(form_id=form.id, reg_no=allocate_reg_no(), full_name=name[:200],
                        email=str(data.get("email") or "")[:254] or None, phone=str(data.get("phone") or "") or None,
                        data=data)
    db.session.add(sub)
    db.session.flush()
    return sub, {}


# ------------------------------------------------------------------ review & certificates

def send_confirmation(form: RegForm, sub: RegSubmission) -> None:
    """Thank-you email to the student with a copy of what they submitted (never blocks the registration)."""
    from flask import current_app
    from app.services import outbox
    if not sub.email:
        return
    facts = []
    for f in form.fields:
        v = sub.data.get(f["key"])
        if v in (None, ""):
            continue
        if isinstance(v, dict):
            v = "Uploaded ✓"
        elif f["type"] == "phone":
            v = f"+91 {v}"
        elif f["type"] == "date":
            try:
                v = date.fromisoformat(v).strftime("%d %b %Y")
            except ValueError:
                pass
        facts.append((f["label"], str(v)))
    first = sub.full_name.split()[0].title() if sub.full_name else "there"
    where = f" at {form.college_name}" if form.college_name else ""
    message = (f"Dear {first},\n\n"
               f"Thank you for registering for “{form.event_name or form.title}”{where}. "
               "We have received your details — a copy is below for your records.\n\n"
               "If anything needs correcting, simply reply to this email and our team will update it for you.\n\n"
               "We look forward to seeing you. All the best!")
    try:
        outbox.send(to=sub.email, subject=f"Registration received — {form.event_name or form.title}", message=message,
                    kind="registration", trigger="auto", category="student_registration",
                    facts=facts, facts_title="Your registration details", actor=None,
                    badge="Registration")
    except Exception as exc:                                  # a bad address must not lose the registration
        current_app.logger.warning("registration confirmation to %s failed: %s", sub.email, exc)


def approve(sub: RegSubmission, actor, overrides: dict | None = None) -> Certificate:
    """Approve the registration and issue its certificate (number = registration ID)."""
    if sub.status == "approved":
        cert = db.session.scalar(select(Certificate).where(Certificate.submission_id == sub.id))
        if cert is not None:
            return cert
    form = db.session.get(RegForm, sub.form_id)
    o = overrides or {}
    event_name = (o.get("event_name") or form.event_name or form.title or "").strip()
    if not event_name:
        raise StudentError("Set the event name on the form before issuing certificates.")
    cert = Certificate(cert_no=sub.reg_no, submission_id=sub.id, form_id=form.id, student_name=sub.full_name,
                       event_name=event_name, event_start=o.get("event_start") or form.event_start,
                       event_end=o.get("event_end") or form.event_end,
                       department=(o.get("department") or form.department or None),
                       cert_type=o.get("cert_type") or form.cert_type or "participation",
                       issue_date=o.get("issue_date") or today_ist(), issued_by=actor.id)
    db.session.add(cert)
    sub.status, sub.reviewed_by, sub.reviewed_at = "approved", actor.id, datetime.now(timezone.utc)
    db.session.flush()
    audit.record("issue_certificate", "certificate", cert.id, module="students", actor=actor,
                 new={"cert_no": cert.cert_no, "student": cert.student_name})
    return cert


def reject(sub: RegSubmission, note: str | None, actor) -> None:
    if sub.status == "approved":
        raise StudentError("This registration already has a certificate. Revoke the certificate instead.")
    sub.status, sub.review_note = "rejected", (note or "").strip() or None
    sub.reviewed_by, sub.reviewed_at = actor.id, datetime.now(timezone.utc)
    audit.record("reject", "reg_submission", sub.id, module="students", actor=actor, reason=sub.review_note)


def revoke(cert: Certificate, reason: str, actor) -> None:
    if not (reason or "").strip():
        raise StudentError("Give a reason for revoking the certificate.")
    cert.status, cert.revoke_reason = "revoked", reason.strip()
    audit.record("revoke", "certificate", cert.id, module="students", actor=actor, reason=cert.revoke_reason)


def restore(cert: Certificate, actor) -> None:
    cert.status, cert.revoke_reason = "valid", None
    audit.record("restore", "certificate", cert.id, module="students", actor=actor)


def update_certificate(cert: Certificate, data: dict, actor) -> None:
    before = audit.snapshot(cert, ["student_name", "event_name", "event_start", "event_end", "department",
                                   "cert_type", "issue_date"])
    for k in ("student_name", "event_name", "department"):
        if data.get(k) is not None:
            setattr(cert, k, data[k].strip() or getattr(cert, k))
    for k in ("event_start", "event_end", "issue_date", "cert_type"):
        if data.get(k):
            setattr(cert, k, data[k])
    old, new = audit.changes(before, audit.snapshot(cert, list(before)))
    if new:
        audit.record("update", "certificate", cert.id, module="students", actor=actor, old=old, new=new)


def lookup(cert_no: str) -> Certificate | None:
    q = re.sub(r"\s+", "", (cert_no or "")).upper()
    if not q:
        return None
    return db.session.scalar(select(Certificate).where(func.upper(Certificate.cert_no) == q))


def counts_by_form() -> dict:
    rows = db.session.execute(select(RegSubmission.form_id, RegSubmission.status, func.count())
                              .group_by(RegSubmission.form_id, RegSubmission.status)).all()
    out: dict = {}
    for fid, st, n in rows:
        out.setdefault(fid, {"pending": 0, "approved": 0, "rejected": 0})[st] = n
    return out


# ------------------------------------------------------------------ corrections (typos reported by students)

def update_submission(sub: RegSubmission, posted, actor) -> None:
    """Fix a student's details. The name / email also change on the certificate and in the next emails."""
    from app.utils.validators import email_error, normalize_phone
    form = db.session.get(RegForm, sub.form_id)
    before = {"full_name": sub.full_name, "email": sub.email, "phone": sub.phone}
    name = re.sub(r"\s+", " ", (posted.get("full_name") or "").strip())
    if not name:
        raise StudentError("The student's name can't be empty — it goes on the certificate.")
    email = (posted.get("email") or "").strip().lower() or None
    if email and email_error(email):
        raise StudentError(email_error(email))
    phone = normalize_phone((posted.get("phone") or "").strip()) or None
    if phone and not PHONE_RE.match(phone):
        raise StudentError("Enter a valid 10-digit mobile number.")
    data = dict(sub.data or {})
    for f in form.fields:
        key = f["key"]
        if f["type"] in ("image", "document") or key in ("full_name", "email", "phone"):
            continue
        if f"x-{key}" in posted:
            val = (posted.get(f"x-{key}") or "").strip()[:2000]
            if val:
                data[key] = val
            else:
                data.pop(key, None)
    data["full_name"], sub.full_name = name, name[:200]
    sub.email, sub.phone = email, phone
    if email:
        data["email"] = email
    if phone:
        data["phone"] = phone
    sub.data = data
    cert = db.session.scalar(select(Certificate).where(Certificate.submission_id == sub.id))
    if cert is not None and cert.student_name != sub.full_name:
        cert.student_name = sub.full_name
    after = {"full_name": sub.full_name, "email": sub.email, "phone": sub.phone}
    audit.record("correct", "reg_submission", sub.id, module="students", actor=actor,
                 old={k: v for k, v in before.items() if before[k] != after[k]} or None,
                 new={k: v for k, v in after.items() if before[k] != after[k]} or {"details": "updated"})


# ------------------------------------------------------------------ import from a Google Form (CSV export)

NAME_HINTS = ("full name", "name of the student", "student name", "name as", "your name", "name")
EMAIL_HINTS = ("email address", "email", "e-mail", "mail id", "gmail")
PHONE_HINTS = ("phone", "mobile", "contact number", "whatsapp", "contact no")
SKIP_HEADERS = ("timestamp",)


def read_csv(data: bytes) -> tuple[list[str], list[list[str]]]:
    import csv
    text_ = None
    for enc in ("utf-8-sig", "cp1252"):
        try:
            text_ = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text_ is None:
        raise StudentError("Couldn't read the file. Download it from Google Forms as CSV and try again.")
    rows = [r for r in csv.reader(io.StringIO(text_)) if any(c.strip() for c in r)]
    if len(rows) < 2:
        raise StudentError("The file has no responses. Use Google Forms → Responses → ⋮ → Download responses (.csv).")
    header = [h.strip() for h in rows[0]]
    return header, [r + [""] * (len(header) - len(r)) for r in rows[1:]]


def guess_column(header: list[str], hints) -> int | None:
    low = [h.lower() for h in header]
    for hint in hints:
        for i, h in enumerate(low):
            if hint in h and not any(s in h for s in SKIP_HEADERS):
                if hints is NAME_HINTS and any(x in h for x in ("college", "father", "parent", "emergency",
                                                                 "institution", "course", "event")):
                    continue
                return i
    return None


def import_rows(form: RegForm, header: list[str], rows: list[list[str]], *, name_col: int, email_col: int | None,
                phone_col: int | None, approve_all: bool, actor) -> dict:
    """Create a registration for each row (other columns kept as extra fields). Rows already imported or
    registered with the same email are skipped."""
    from app.utils.validators import email_error, normalize_phone
    if name_col is None or not (0 <= name_col < len(header)):
        raise StudentError("Choose the column with the student's name.")
    existing = {e.lower() for e in db.session.scalars(select(RegSubmission.email).where(
        RegSubmission.form_id == form.id, RegSubmission.email.is_not(None)))}
    # extra columns become (optional) fields on the form so they show up and export
    fields = list(form.fields)
    by_label = {f["label"].strip().lower(): f["key"] for f in fields}
    taken = {f["key"] for f in fields}
    col_key = {}
    for i, h in enumerate(header):
        if i in (name_col, email_col, phone_col) or not h or h.lower() in SKIP_HEADERS:
            continue
        key = by_label.get(h.lower())
        if key is None:
            key = _slug(h, taken)
            taken.add(key)
            fields.append(_f(key, h[:200], "text", required=False))
            by_label[h.lower()] = key
        col_key[i] = key
    form.fields = fields
    added, skipped, problems = 0, 0, []
    for n, row in enumerate(rows, start=2):
        name = re.sub(r"\s+", " ", row[name_col].strip())
        if not name:
            skipped += 1
            continue
        email = row[email_col].strip().lower() if email_col is not None else ""
        if email and email_error(email):
            problems.append(f"Row {n} ({name}): email “{email}” looks wrong — imported without it.")
            email = ""
        if email and email in existing:
            skipped += 1
            continue
        phone = normalize_phone(row[phone_col].strip()) if phone_col is not None and row[phone_col].strip() else ""
        data = {"full_name": name}
        if email:
            data["email"] = email
        if phone:
            data["phone"] = phone
        for i, key in col_key.items():
            if row[i].strip():
                data[key] = row[i].strip()[:2000]
        sub = RegSubmission(form_id=form.id, reg_no=allocate_reg_no(), full_name=name[:200], email=email or None,
                            phone=phone or None, data=data)
        db.session.add(sub)
        db.session.flush()
        if email:
            existing.add(email)
        if approve_all:
            approve(sub, actor)
        added += 1
    audit.record("import_csv", "reg_form", form.id, module="students", actor=actor,
                 new={"added": added, "skipped": skipped, "approved": approve_all})
    return {"added": added, "skipped": skipped, "problems": problems}
