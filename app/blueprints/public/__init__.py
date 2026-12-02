"""Pages that work without signing in: feedback forms (/f/<token>), email acknowledgements (/ack/<token>),
student registration (/r/<token>) and certificate verification (/verify)."""
from __future__ import annotations

from datetime import datetime, timezone

import io

from flask import Blueprint, abort, redirect, render_template, request, send_file, url_for
from sqlalchemy import select

from app.blueprints.auth.forms import EmptyForm
from app.extensions import db, limiter
from app.models import Certificate, EmailLog, FeedbackForm, File, RegForm
from app.services import feedback as svc
from app.services import students as ssvc
from app.services.storage import read_bytes

bp = Blueprint("public", __name__)


@bp.route("/f/<token>", methods=["GET", "POST"])
def feedback_form(token: str):
    form = db.session.scalar(select(FeedbackForm).where(FeedbackForm.token == token))
    if form is None or form.status == "draft":
        abort(404)
    if not svc.is_open(form):
        return render_template("public/feedback_closed.html", form=form)
    errors, values = {}, {}
    if request.method == "POST":
        if not EmptyForm().validate_on_submit():
            abort(400)
        if request.form.get("website"):              # honeypot: bots fill every field
            return render_template("public/feedback_thanks.html", form=form)
        resp, errors = svc.submit(form, request.form, request.headers.get("X-Forwarded-For", request.remote_addr))
        if resp is not None:
            db.session.commit()
            return render_template("public/feedback_thanks.html", form=form)
        values = request.form
    return render_template("public/feedback_form.html", form=form, questions=svc.questions(form), errors=errors,
                           values=values, about=svc.about(form), empty=EmptyForm())


@bp.route("/ack/<token>", methods=["GET", "POST"])
def ack(token: str):
    log = db.session.scalar(select(EmailLog).where(EmailLog.ack_token == token))
    if log is None:
        abort(404)
    if request.method == "POST":
        if not EmptyForm().validate_on_submit():
            abort(400)
        if log.acknowledged_at is None:
            log.acknowledged_at = datetime.now(timezone.utc)
            db.session.commit()
    return render_template("public/ack.html", log=log, empty=EmptyForm())


# ------------------------------------------------------------------ student registration

@bp.route("/r/<token>", methods=["GET", "POST"])
@limiter.limit("20 per minute", methods=["POST"])
def register(token: str):
    form = db.session.scalar(select(RegForm).where(RegForm.token == token))
    if form is None:
        abort(404)
    if not ssvc.is_open(form):
        return render_template("public/register_closed.html", form=form)
    errors, values = {}, {}
    if request.method == "POST":
        if not EmptyForm().validate_on_submit():
            abort(400)
        if request.form.get("website"):                      # honeypot
            abort(400)
        sub, errors = ssvc.submit(form, request.form, request.files)
        if sub is not None:
            ssvc.send_confirmation(form, sub)
            db.session.commit()
            return render_template("public/register_done.html", form=form, sub=sub)
        db.session.rollback()
        values = request.form
    return render_template("public/register_form.html", form=form, errors=errors, values=values, empty=EmptyForm())


# ------------------------------------------------------------------ certificate verification

def _company():
    from app.services.invoices import company
    return company()


def _logo_url(form_id):
    if form_id is None:
        return None
    f = db.session.get(RegForm, form_id)
    return url_for("public.reg_logo", form_id=f.id) if f and f.logo_file_id else None


@bp.get("/verify")
@limiter.limit("60 per minute")
def verify():
    q = (request.args.get("id") or "").strip()
    if q:
        return redirect(url_for("public.verify_cert", cert_no=q.upper().replace(" ", "")))
    return render_template("public/verify.html", cert=None, searched=None, college_logo=None, company=_company())


@bp.get("/verify/<cert_no>")
@limiter.limit("60 per minute")
def verify_cert(cert_no: str):
    cert = ssvc.lookup(cert_no)
    college = db.session.get(RegForm, cert.form_id) if cert and cert.form_id else None
    from app.services import certificates as cs
    can_download = bool(cert and cert.status == "valid" and cert.form_id and cs.template_for(cert.form_id))
    return render_template("public/verify.html", cert=cert, searched=cert_no, college=college,
                           college_logo=_logo_url(cert.form_id) if cert else None, can_download=can_download,
                           cert_types=ssvc.CERT_TYPE_LABELS, company=_company())


@bp.get("/verify/<cert_no>/download")
@limiter.limit("20 per minute")
def download_cert(cert_no: str):
    """The student's certificate PDF (valid certificates only, and only when a design was uploaded)."""
    from flask import Response
    from app.services import certificates as cs
    cert = ssvc.lookup(cert_no)
    if cert is None or cert.status != "valid":
        abort(404)
    data = cs.certificate_pdf(cert)
    if data is None:
        abort(404)
    resp = Response(data, mimetype="application/pdf")
    resp.headers["Content-Disposition"] = f'attachment; filename="{cs.pdf_name(cert)}"'
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@bp.get("/verify/logo/<uuid:form_id>")
def reg_logo(form_id):
    form = db.session.get(RegForm, form_id)
    if form is None or not form.logo_file_id:
        abort(404)
    f = db.session.get(File, form.logo_file_id)
    resp = send_file(io.BytesIO(read_bytes(f)), mimetype=f.mime_type, max_age=3600)
    return resp
