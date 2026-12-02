"""Agreements register (admins): every project, workshop, program, event and employee/trainer, with its agreement."""
from __future__ import annotations

import uuid

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from flask_wtf import FlaskForm
from flask_wtf.file import FileField
from wtforms import DateField, DecimalField, HiddenField, SelectField, StringField, TextAreaField
from wtforms.validators import Length, NumberRange, Optional

from app.extensions import db
from app.security import safe_next
from app.security.decorators import require_admin
from app.services import agreements as svc
from app.services.storage import StorageError

bp = Blueprint("agreements", __name__, url_prefix="/agreements")
bp.before_request(require_admin)

KINDS = [("", "Everything"), ("project", "Projects"), ("workshop", "Workshops"), ("program", "Programs"),
         ("event", "Events"), ("people", "Employees & trainers"), ("trainer", "Trainers only")]
STATUS_FILTERS = [("", "Any status"), ("missing", "No agreement yet"), ("pending", "Draft / awaiting signature"),
                  ("signed", "Signed"), ("expiring", f"Expiring in {svc.EXPIRING_DAYS} days"), ("expired", "Expired"),
                  ("terminated", "Terminated")]
ENG_PREFIX = {"project": "projects", "workshop": "workshops", "program": "programs", "event": "events"}


class AgreementForm(FlaskForm):
    title = StringField("Agreement title", validators=[Optional(), Length(max=200)])
    agreement_no = StringField("Agreement / reference no.", validators=[Optional(), Length(max=60)])
    status = SelectField("Status", choices=list(svc.STATUS_LABELS.items()), default="draft")
    signed_on = DateField("Signed on", validators=[Optional()])
    valid_from = DateField("Valid from", validators=[Optional()])
    valid_until = DateField("Valid until", validators=[Optional()], description="Leave blank if open-ended.")
    amount = DecimalField("Agreed amount (₹)", places=2, validators=[Optional(), NumberRange(min=0)])
    payment_terms = StringField("Payment terms", validators=[Optional(), Length(max=300)],
                                description="e.g. 50% advance, 50% on completion · ₹2,500 per day, paid monthly")
    terms = TextAreaField("Scope & key terms", validators=[Optional(), Length(max=4000)])
    notes = TextAreaField("Internal notes (admins only)", validators=[Optional(), Length(max=2000)])
    file = FileField("Upload signed copy (PDF or image)")
    next = HiddenField()


def parent_url(entity_type: str, obj) -> str:
    if entity_type == "engagement":
        return url_for(f"{ENG_PREFIX[obj.type]}.detail", eng_id=obj.id, tab="agreement")
    return url_for("employees.profile", emp_id=obj.id, tab="agreement")


@bp.get("/")
def index():
    f = {"kind": request.args.get("kind", ""), "status": request.args.get("status", ""),
         "q": (request.args.get("q") or "").strip()}
    if f["kind"] not in dict(KINDS):
        f["kind"] = ""
    if f["status"] not in dict(STATUS_FILTERS):
        f["status"] = ""
    everything = svc.register()
    counts = {"missing": sum(r["eff"] == "missing" for r in everything),
              "pending": sum(r["eff"] in ("draft", "sent") for r in everything),
              "signed": sum(r["eff"] == "signed" for r in everything),
              "expiring": sum(r["expiring"] for r in everything),
              "expired": sum(r["eff"] == "expired" for r in everything)}
    return render_template("agreements/index.html", rows=svc.filter_rows(everything, **f), f=f, counts=counts,
                           kinds=KINDS, status_filters=STATUS_FILTERS, labels=svc.STATUS_LABELS, eng_prefix=ENG_PREFIX)


@bp.route("/<entity_type>/<uuid:entity_id>", methods=["GET", "POST"])
def edit(entity_type: str, entity_id: uuid.UUID):
    obj = svc.parent(entity_type, entity_id)
    if obj is None:
        abort(404)
    ag = svc.get(entity_type, entity_id)
    form = AgreementForm(obj=ag)
    back = safe_next(request.values.get("next")) or parent_url(entity_type, obj)
    if request.method == "GET":
        form.next.data = back
        if ag is None:
            for k, v in svc.defaults(entity_type, obj).items():
                getattr(form, k).data = v
    if form.validate_on_submit():
        data = {k: getattr(form, k).data for k in svc.FIELDS}
        try:
            svc.save(entity_type, entity_id, data, upload=form.file.data, actor=current_user)
        except (svc.AgreementError, StorageError) as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Agreement saved.", "success")
            return redirect(back)
    return render_template("agreements/form.html", form=form, ag=ag, obj=obj, entity_type=entity_type, back=back,
                           docs=svc.documents(entity_type, entity_id))
