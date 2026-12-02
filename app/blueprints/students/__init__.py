"""Student registration forms & certificates (admins)."""
from __future__ import annotations

import csv
import io
import uuid

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import func, or_, select

from app.blueprints.auth.forms import EmptyForm
from app.extensions import db
from app.models import Certificate, Engagement, RegForm, RegSubmission
from app.security.decorators import require_admin
from app.services import students as svc
from app.services.storage import StorageError
from app.utils.params import absolute_url, as_date, as_uuid

bp = Blueprint("students", __name__, url_prefix="/students")
bp.before_request(require_admin)


def _form_or_404(form_id) -> RegForm:
    return db.session.get(RegForm, form_id) or abort(404)


def _sub_or_404(sub_id) -> RegSubmission:
    return db.session.get(RegSubmission, sub_id) or abort(404)


def _check():
    if not EmptyForm().validate_on_submit():
        abort(400)


# ------------------------------------------------------------------ forms

@bp.get("/")
def index():
    forms = db.session.scalars(select(RegForm).order_by(RegForm.created_at.desc())).all()
    counts = svc.counts_by_form()
    total_certs = db.session.scalar(select(func.count()).select_from(Certificate).where(Certificate.status == "valid")) or 0
    pending = sum(c.get("pending", 0) for c in counts.values())
    return render_template("students/index.html", forms=forms, counts=counts, purposes=svc.PURPOSE_LABELS,
                           total_certs=total_certs, pending=pending,
                           links={f.id: absolute_url("public.register", token=f.token) for f in forms},
                           verify_url=absolute_url("public.verify"))


@bp.route("/forms/new", methods=["GET", "POST"])
@bp.route("/forms/<uuid:form_id>/edit", methods=["GET", "POST"])
def edit(form_id: uuid.UUID | None = None):
    form = _form_or_404(form_id) if form_id else None
    engs = db.session.scalars(select(Engagement).where(Engagement.deleted_at.is_(None))
                              .order_by(Engagement.start_date.desc().nullslast())).all()
    if request.method == "POST":
        _check()
        data = {k: request.form.get(k, "") for k in ("title", "college_name", "intro", "event_name", "department")}
        data.update(purpose=request.form.get("purpose") if request.form.get("purpose") in svc.PURPOSE_LABELS else "other",
                    cert_type=request.form.get("cert_type") if request.form.get("cert_type") in svc.CERT_TYPE_LABELS
                    else "participation",
                    closes_on=as_date(request.form.get("closes_on")), event_start=as_date(request.form.get("event_start")),
                    event_end=as_date(request.form.get("event_end")),
                    engagement_id=as_uuid(request.form.get("engagement_id")))
        fields = svc.parse_fields(request.form)
        try:
            saved = svc.save_form(form, data, fields, request.files.get("logo"), current_user)
        except (svc.StudentError, StorageError) as exc:
            db.session.rollback()
            flash(str(exc), "error")
            values, field_rows = data, fields
        else:
            db.session.commit()
            flash("Form saved. Share the link below with the students.", "success")
            return redirect(url_for("students.form_detail", form_id=saved.id))
    else:
        values = ({k: getattr(form, k) for k in ("title", "purpose", "college_name", "intro", "event_name", "department",
                                                 "cert_type", "closes_on", "event_start", "event_end", "engagement_id")}
                  if form else {"purpose": request.args.get("purpose", "workshop"), "cert_type": "participation",
                                "engagement_id": as_uuid(request.args.get("engagement_id"))})
        if form is None and values.get("engagement_id"):
            e = db.session.get(Engagement, values["engagement_id"])
            if e is not None:
                values.update(title=e.title, event_name=e.title, event_start=e.start_date, event_end=e.end_date,
                              purpose=e.type if e.type in svc.PURPOSE_LABELS else "other")
        field_rows = form.fields if form else svc.default_fields()
    return render_template("students/edit.html", form=form, values=values, fields=field_rows, engs=engs,
                           types=svc.FIELD_TYPES, purposes=svc.PURPOSE_LABELS, cert_types=svc.CERT_TYPE_LABELS,
                           locked=svc.LOCKED_KEYS, empty=EmptyForm())


@bp.get("/forms/<uuid:form_id>")
def form_detail(form_id: uuid.UUID):
    form = _form_or_404(form_id)
    status = request.args.get("status", "")
    q = (request.args.get("q") or "").strip()
    stmt = select(RegSubmission).where(RegSubmission.form_id == form.id)
    if status in ("pending", "approved", "rejected"):
        stmt = stmt.where(RegSubmission.status == status)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(RegSubmission.full_name.ilike(like), RegSubmission.reg_no.ilike(like),
                              RegSubmission.email.ilike(like), RegSubmission.phone.ilike(like)))
    subs = db.session.scalars(stmt.order_by(RegSubmission.submitted_at.desc())).all()
    counts = svc.counts_by_form().get(form.id, {"pending": 0, "approved": 0, "rejected": 0})
    certs = {c.submission_id: c for c in db.session.scalars(select(Certificate).where(Certificate.form_id == form.id))}
    from app.services import certificates as cs
    return render_template("students/form_detail.html", form=form, subs=subs, counts=counts, certs=certs,
                           tpl=cs.template_for(form.id), sc=cs.send_counts(form.id),
                           f={"status": status, "q": q}, link=absolute_url("public.register", token=form.token),
                           is_open=svc.is_open(form), purposes=svc.PURPOSE_LABELS,
                           cert_types=svc.CERT_TYPE_LABELS, empty=EmptyForm())


@bp.post("/forms/<uuid:form_id>/status")
def form_status(form_id: uuid.UUID):
    _check()
    form = _form_or_404(form_id)
    form.status = "closed" if form.status == "open" else "open"
    db.session.commit()
    flash("Registrations " + ("re-opened." if form.status == "open" else "closed."), "success")
    return redirect(url_for("students.form_detail", form_id=form.id))


@bp.post("/forms/<uuid:form_id>/approve")
def approve_many(form_id: uuid.UUID):
    _check()
    form = _form_or_404(form_id)
    ids = [as_uuid(x) for x in request.form.getlist("ids")]
    subs = db.session.scalars(select(RegSubmission).where(RegSubmission.form_id == form.id,
                                                          RegSubmission.id.in_([i for i in ids if i]),
                                                          RegSubmission.status != "approved")).all()
    try:
        for s in subs:
            svc.approve(s, current_user)
    except svc.StudentError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        db.session.commit()
        flash(f"{len(subs)} certificate{'s' if len(subs) != 1 else ''} issued." if subs
              else "Tick the registrations to approve.", "success" if subs else "error")
    return redirect(url_for("students.form_detail", form_id=form.id, status=request.form.get("back_status", "")))


@bp.get("/forms/<uuid:form_id>/export.csv")
def export(form_id: uuid.UUID):
    """Every registration of this form with every answer, certificate and email status (Excel or CSV)."""
    form = _form_or_404(form_id)
    return _export_submissions([form], request.args.get("export") or "csv", f"registrations-{form.token}")


@bp.get("/export")
def export_all():
    """Every registration across all forms (one sheet; each form's own questions become columns)."""
    forms = db.session.scalars(select(RegForm).order_by(RegForm.created_at)).all()
    return _export_submissions(forms, request.args.get("export") or "xlsx", "student-registrations-all")


def _export_submissions(forms, fmt, name):
    from app.services import exports
    if fmt not in exports.FORMATS:
        fmt = "csv"
    fields, seen = [], set()
    for fm in forms:
        for f in fm.fields:
            if f["label"] not in seen and f["key"] not in ("full_name", "email", "phone"):
                seen.add(f["label"])
                fields.append(f)
    by_form = {fm.id: fm for fm in forms}
    subs = db.session.scalars(select(RegSubmission).where(RegSubmission.form_id.in_(list(by_form)))
                              .order_by(RegSubmission.reg_no)).all() if forms else []
    certs = {c.submission_id: c for c in db.session.scalars(select(Certificate).where(
        Certificate.submission_id.in_([s.id for s in subs])))} if subs else {}
    cols = [("Reg. ID", "text"), ("Form", "text"), ("College", "text"), ("Event", "text"), ("Student name", "text"),
            ("Email", "text"), ("Phone", "text"), ("Status", "text"), ("Submitted", "datetime")]
    cols += [(f["label"], "text") for f in fields]
    cols += [("Certificate no.", "text"), ("Certificate status", "text"), ("Certificate type", "text"),
             ("Issue date", "date"), ("Certificate emailed", "text"), ("Emailed on", "datetime"),
             ("Email error", "text")]
    label_to_key = {}
    for fm in forms:
        for f in fm.fields:
            label_to_key.setdefault(fm.id, {})[f["label"]] = f["key"]
    out = []
    for s_ in subs:
        fm, c = by_form[s_.form_id], certs.get(s_.id)
        keys = label_to_key.get(fm.id, {})
        row = [s_.reg_no, fm.title, fm.college_name, fm.event_name, s_.full_name, s_.email, s_.phone,
               s_.status.capitalize(), s_.submitted_at]
        for f in fields:
            v = s_.data.get(keys.get(f["label"], "__missing__"))
            row.append(v.get("name") if isinstance(v, dict) else v)
        row += [c.cert_no if c else None, c.status.capitalize() if c else None,
                svc.CERT_TYPE_LABELS.get(c.cert_type) if c else None, c.issue_date if c else None,
                {"sent": "Yes", "failed": "Failed", "queued": "Waiting", "sending": "Sending"}.get(c.email_status, "No")
                if c else None, c.emailed_at if c else None, c.email_error if c else None]
        out.append(row)
    return exports.respond(name, cols, out, fmt, actor=current_user, module="students")


# ------------------------------------------------------------------ one registration

@bp.route("/registrations/<uuid:sub_id>", methods=["GET", "POST"])
def submission(sub_id: uuid.UUID):
    sub = _sub_or_404(sub_id)
    form = db.session.get(RegForm, sub.form_id)
    cert = db.session.scalar(select(Certificate).where(Certificate.submission_id == sub.id))
    if request.method == "POST":
        _check()
        action = request.form.get("action")
        try:
            if action == "approve":
                svc.approve(sub, current_user, {
                    "event_name": request.form.get("event_name"), "department": request.form.get("department"),
                    "event_start": as_date(request.form.get("event_start")),
                    "event_end": as_date(request.form.get("event_end")),
                    "issue_date": as_date(request.form.get("issue_date")),
                    "cert_type": request.form.get("cert_type") if request.form.get("cert_type") in svc.CERT_TYPE_LABELS else None})
                msg = f"Certificate {sub.reg_no} issued."
            elif action == "reject":
                svc.reject(sub, request.form.get("note"), current_user)
                msg = "Registration rejected."
            else:
                abort(400)
        except svc.StudentError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(msg, "success")
        return redirect(url_for("students.submission", sub_id=sub.id))
    return render_template("students/submission.html", sub=sub, form=form, cert=cert, empty=EmptyForm(),
                           cert_types=svc.CERT_TYPE_LABELS,
                           verify_link=absolute_url("public.verify_cert", cert_no=cert.cert_no) if cert else None)


# ------------------------------------------------------------------ certificates register

@bp.get("/certificates")
def certificates():
    q = (request.args.get("q") or "").strip()
    status = request.args.get("status", "")
    form_id = as_uuid(request.args.get("form"))
    stmt = select(Certificate)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Certificate.cert_no.ilike(like), Certificate.student_name.ilike(like),
                              Certificate.event_name.ilike(like)))
    if status in ("valid", "revoked"):
        stmt = stmt.where(Certificate.status == status)
    if form_id:
        stmt = stmt.where(Certificate.form_id == form_id)
    certs = db.session.scalars(stmt.order_by(Certificate.created_at.desc()).limit(500)).all()
    forms = db.session.scalars(select(RegForm).order_by(RegForm.title)).all()
    return render_template("students/certificates.html", certs=certs, forms=forms,
                           f={"q": q, "status": status, "form": form_id}, cert_types=svc.CERT_TYPE_LABELS,
                           verify_url=absolute_url("public.verify"))


@bp.route("/certificates/<uuid:cert_id>", methods=["GET", "POST"])
def certificate(cert_id: uuid.UUID):
    cert = db.session.get(Certificate, cert_id) or abort(404)
    if request.method == "POST":
        _check()
        action = request.form.get("action")
        try:
            if action == "save":
                svc.update_certificate(cert, {
                    "student_name": request.form.get("student_name"), "event_name": request.form.get("event_name"),
                    "department": request.form.get("department"),
                    "event_start": as_date(request.form.get("event_start")),
                    "event_end": as_date(request.form.get("event_end")),
                    "issue_date": as_date(request.form.get("issue_date")),
                    "cert_type": request.form.get("cert_type") if request.form.get("cert_type") in svc.CERT_TYPE_LABELS else None},
                    current_user)
                msg = "Certificate updated."
            elif action == "revoke":
                svc.revoke(cert, request.form.get("reason", ""), current_user)
                msg = "Certificate revoked — it now shows as not valid."
            elif action == "restore":
                svc.restore(cert, current_user)
                msg = "Certificate is valid again."
            else:
                abort(400)
        except svc.StudentError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(msg, "success")
        return redirect(url_for("students.certificate", cert_id=cert.id))
    sub = db.session.get(RegSubmission, cert.submission_id) if cert.submission_id else None
    return render_template("students/certificate.html", cert=cert, sub=sub, empty=EmptyForm(),
                           cert_types=svc.CERT_TYPE_LABELS,
                           verify_link=absolute_url("public.verify_cert", cert_no=cert.cert_no))


# ------------------------------------------------------------------ correct a student's details

@bp.route("/registrations/<uuid:sub_id>/edit", methods=["GET", "POST"])
def edit_submission(sub_id: uuid.UUID):
    sub = _sub_or_404(sub_id)
    form = db.session.get(RegForm, sub.form_id)
    if request.method == "POST":
        _check()
        try:
            svc.update_submission(sub, request.form, current_user)
        except svc.StudentError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Details updated. The certificate now uses the corrected name.", "success")
            return redirect(url_for("students.submission", sub_id=sub.id))
    return render_template("students/edit_submission.html", sub=sub, form=form, empty=EmptyForm())


# ------------------------------------------------------------------ import a Google Form (CSV)

@bp.route("/forms/<uuid:form_id>/import", methods=["GET", "POST"])
def import_csv(form_id: uuid.UUID):
    form = _form_or_404(form_id)
    header = rows = None
    guess = {}
    if request.method == "POST":
        _check()
        try:
            if request.files.get("csv") and request.files["csv"].filename:
                raw = request.files["csv"].read(5 * 1024 * 1024 + 1)
                if len(raw) > 5 * 1024 * 1024:
                    raise svc.StudentError("The file is too large (5 MB at most).")
                header, rows = svc.read_csv(raw)
                guess = {"name": svc.guess_column(header, svc.NAME_HINTS),
                         "email": svc.guess_column(header, svc.EMAIL_HINTS),
                         "phone": svc.guess_column(header, svc.PHONE_HINTS)}
                return render_template("students/import.html", form=form, header=header, rows=rows,
                                       csv_text=raw.decode("utf-8-sig", errors="replace"), guess=guess,
                                       empty=EmptyForm())
            text_ = request.form.get("csv_text") or ""
            header, rows = svc.read_csv(text_.encode("utf-8"))

            def col(name):
                v = request.form.get(name, "")
                return int(v) if v.isdigit() and int(v) < len(header) else None
            res = svc.import_rows(form, header, rows, name_col=col("name_col"), email_col=col("email_col"),
                                  phone_col=col("phone_col"), approve_all=request.form.get("approve") == "on",
                                  actor=current_user)
        except svc.StudentError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            msg = f"Imported {res['added']} student{'s' if res['added'] != 1 else ''}"
            if res["skipped"]:
                msg += f" · skipped {res['skipped']} (already in the list or no name)"
            flash(msg + ".", "success")
            for p in res["problems"][:10]:
                flash(p, "warning")
            return redirect(url_for("students.form_detail", form_id=form.id))
    return render_template("students/import.html", form=form, header=None, rows=None, empty=EmptyForm())


# ------------------------------------------------------------------ certificate design

@bp.route("/forms/<uuid:form_id>/certificate", methods=["GET", "POST"])
def design(form_id: uuid.UUID):
    from app.services import certificates as cs
    form = _form_or_404(form_id)
    tpl = cs.template_for(form.id)
    if request.method == "POST":
        _check()
        try:
            if request.form.get("action") == "upload":
                cs.save_design(form, request.files.get("design"), current_user)
                msg = "Design uploaded. Now place the name and certificate ID, then save."
            elif tpl is not None:
                cs.save_layout(tpl, request.form, current_user)
                msg = "Certificate layout saved."
            else:
                abort(400)
        except cs.CertError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(msg, "success")
        return redirect(url_for("students.design", form_id=form.id))
    sample = db.session.scalars(select(Certificate).where(Certificate.form_id == form.id)
                                .order_by(Certificate.cert_no)).first()
    return render_template("students/design.html", form=form, tpl=tpl, lay=cs.layout_of(tpl), fonts=cs.FONTS,
                           sample_name=request.args.get("name") or (sample.student_name if sample else "Student Name"),
                           sample_code=sample.cert_no if sample else "FYN-26-2801", empty=EmptyForm())


@bp.get("/forms/<uuid:form_id>/certificate/preview.png")
def design_preview(form_id: uuid.UUID):
    from flask import send_file
    from app.models import File
    from app.services import certificates as cs
    from app.services.storage import read_bytes
    tpl = cs.template_for(form_id) or abort(404)
    f = db.session.get(File, tpl.preview_file_id) or abort(404)
    return send_file(io.BytesIO(read_bytes(f)), mimetype="image/png", max_age=60)


@bp.get("/forms/<uuid:form_id>/certificate/sample.pdf")
def design_sample(form_id: uuid.UUID):
    from app.services import certificates as cs
    tpl = cs.template_for(form_id) or abort(404)
    name = (request.args.get("name") or "Student Name")[:120]
    code = (request.args.get("code") or "FYN-26-2801")[:40]
    resp = Response(cs.render(tpl, name, code), mimetype="application/pdf")
    resp.headers["Content-Disposition"] = 'inline; filename="certificate-sample.pdf"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.get("/certificates/<uuid:cert_id>/pdf")
def certificate_pdf(cert_id: uuid.UUID):
    from app.services import certificates as cs
    cert = db.session.get(Certificate, cert_id) or abort(404)
    data = cs.certificate_pdf(cert)
    if data is None:
        flash("Upload the certificate design for this form first.", "error")
        return redirect(url_for("students.certificate", cert_id=cert.id))
    resp = Response(data, mimetype="application/pdf")
    disp = "attachment" if request.args.get("download") else "inline"
    resp.headers["Content-Disposition"] = f'{disp}; filename="{cs.pdf_name(cert)}"'
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


# ------------------------------------------------------------------ send certificates by email

@bp.route("/forms/<uuid:form_id>/send", methods=["GET", "POST"])
def send(form_id: uuid.UUID):
    from app.services import certificates as cs
    from app.services import outbox
    form = _form_or_404(form_id)
    tpl = cs.template_for(form.id)
    if request.method == "POST":
        _check()
        action = request.form.get("action")
        try:
            if action == "queue":
                try:
                    count = int(request.form.get("count") or 0)
                except ValueError:
                    count = 0
                n = cs.queue(form, count=count, account_id=as_uuid(request.form.get("account_id")),
                             subject=request.form.get("subject", ""), message=request.form.get("message", ""),
                             include_failed=request.form.get("include_failed") == "on", actor=current_user)
                db.session.commit()
                cs.start_worker(form.id, current_user.id)
                flash(f"Sending {n} certificate{'s' if n != 1 else ''} now. You can leave this page — "
                      "progress is saved for each student.", "success")
            elif action == "one":
                cert = db.session.get(Certificate, as_uuid(request.form.get("cert_id"))) or abort(404)
                if cert.form_id != form.id:
                    abort(404)
                cs.queue(form, ids=[cert.id], account_id=as_uuid(request.form.get("account_id")),
                         subject=tpl.email_subject or cs.DEFAULT_SUBJECT if tpl else "",
                         message=tpl.email_message or cs.DEFAULT_MESSAGE if tpl else "", actor=current_user)
                db.session.commit()
                cs.start_worker(form.id, current_user.id)
                flash(f"Sending the certificate to {cert.student_name}.", "success")
            elif action == "resume":
                n = cs.resume(form.id)
                db.session.commit()
                cs.start_worker(form.id, current_user.id)
                flash("Sending resumed." if n or cs.send_counts(form.id)["queued"] else "Nothing was waiting.", "success")
            elif action == "cancel":
                n = cs.cancel_queue(form.id)
                db.session.commit()
                flash(f"Stopped. {n} certificate{'s' if n != 1 else ''} put back as not sent.", "success")
            else:
                abort(400)
        except cs.CertError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        return redirect(request.form.get("back") if (request.form.get("back") or "").startswith("/students/")
                        else url_for("students.send", form_id=form.id))
    counts = cs.send_counts(form.id)
    show = request.args.get("show", "")
    stmt = (select(Certificate, RegSubmission.email).join(RegSubmission, RegSubmission.id == Certificate.submission_id,
                                                          isouter=True)
            .where(Certificate.form_id == form.id, Certificate.status == "valid"))
    if show == "queued":
        stmt = stmt.where(Certificate.email_status.in_(("queued", "sending")))
    elif show in ("not_sent", "sent", "failed"):
        stmt = stmt.where(Certificate.email_status == show)
    q = (request.args.get("q") or "").strip()
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Certificate.student_name.ilike(like), Certificate.cert_no.ilike(like),
                              RegSubmission.email.ilike(like)))
    rows = db.session.execute(stmt.order_by(Certificate.cert_no)).all()
    usage = outbox.account_usage()
    default_count = counts["remaining"] - counts["no_email"]
    if usage:
        default_count = min(default_count, usage[0]["left"])
    return render_template("students/send.html", form=form, tpl=tpl, counts=counts, rows=rows, usage=usage,
                           default_count=max(default_count, 0), running=cs.is_running(form.id),
                           subject=(tpl.email_subject if tpl and tpl.email_subject else cs.DEFAULT_SUBJECT),
                           message=(tpl.email_message if tpl and tpl.email_message else cs.DEFAULT_MESSAGE),
                           placeholders=cs.PLACEHOLDERS, f={"show": show, "q": q}, empty=EmptyForm(),
                           backend=current_app.config.get("MAIL_BACKEND"))
