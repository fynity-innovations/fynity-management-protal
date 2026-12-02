"""Self-registration for trainers / employees: email → one-time code → details form → admin approval.

Two ways in, same flow:
  * /join/<token>  — a registration link an admin created (can be locked to one email, limited uses)
  * /join/signup   — the open "Sign up" button on the login page
No login is needed. The browser session only remembers which application belongs to this link.
The role (trainer / employee …), start date and employee ID are assigned by an admin on approval.
"""
from __future__ import annotations

import uuid

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from sqlalchemy import select

from app.blueprints.employees.details import chosen_files, jsonable, save_files, split
from app.blueprints.employees.forms import ApplicationForm, OtpForm, StartForm, missing_required
from app.extensions import db, limiter
from app.models import EmployeeApplication, FileLink
from app.services import people
from app.services.storage import StorageError

bp = Blueprint("onboarding", __name__, url_prefix="/join")
SESSION_KEY = "onboarding_app"


def _current_app_for(token: str) -> EmployeeApplication | None:
    data = session.get(SESSION_KEY) or {}
    if data.get("token") != token:
        return None
    try:
        return db.session.get(EmployeeApplication, uuid.UUID(data["app_id"]))
    except (KeyError, ValueError):
        return None


@bp.get("/")
def signup():
    """Open sign-up is switched off — registration is by invitation (an admin sends a personal link)."""
    return render_template("onboarding/invalid.html", invite_only=True), 404


@bp.route("/<token>", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def start(token: str):
    invite = people.invite_from_token(token)
    if invite is None:
        return render_template("onboarding/invalid.html"), 410
    form = StartForm()
    if request.method == "GET" and getattr(invite, "email", None):
        form.email.data = invite.email
    if form.validate_on_submit():
        try:
            app_ = people.start_application(invite, form.email.data)
        except people.PeopleError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            session[SESSION_KEY] = {"token": token, "app_id": str(app_.id)}
            flash(f"We sent a 6-digit code to {app_.email}.", "success")
            return redirect(url_for("onboarding.verify", token=token))
    return render_template("onboarding/start.html", form=form, invite=invite)


@bp.route("/<token>/verify", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def verify(token: str):
    if people.invite_from_token(token) is None:
        return render_template("onboarding/invalid.html"), 410
    app_ = _current_app_for(token)
    if app_ is None:
        return redirect(url_for("onboarding.start", token=token))
    if app_.email_verified_at:
        return redirect(url_for("onboarding.application", token=token))
    form = OtpForm()
    if request.method == "POST" and request.form.get("resend"):
        try:
            people.send_otp(app_)
            db.session.commit()
            flash("A new code is on its way.", "success")
        except people.PeopleError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        return redirect(url_for("onboarding.verify", token=token))
    if form.validate_on_submit():
        try:
            ok = people.verify_otp(app_, form.code.data)
        except people.PeopleError as exc:
            db.session.commit()
            flash(str(exc), "error")
        else:
            db.session.commit()
            if ok:
                return redirect(url_for("onboarding.application", token=token))
            flash("That code isn't right. Check the email and try again.", "error")
    return render_template("onboarding/verify.html", form=form, email=app_.email)


def _uploaded(app_) -> set[str]:
    return set(db.session.scalars(select(FileLink.category).where(
        FileLink.entity_type == "employee_application", FileLink.entity_id == app_.id, FileLink.deleted_at.is_(None))))


@bp.route("/<token>/form", methods=["GET", "POST"])
@limiter.limit("20 per minute", methods=["POST"])
def application(token: str):
    invite = people.invite_from_token(token)
    app_ = _current_app_for(token)
    if app_ is not None and app_.status == "pending_approval":
        return redirect(url_for("onboarding.done"))
    if invite is None:
        return render_template("onboarding/invalid.html"), 410
    if app_ is None or not app_.email_verified_at:
        return redirect(url_for("onboarding.start", token=token))
    initial = _initial(app_.form_data or {})
    if not initial.get("full_name") and getattr(invite, "full_name", None):
        initial["full_name"] = invite.full_name
    form = ApplicationForm(data=initial if request.method == "GET" else None)
    saved_sens = people.application_sensitive(app_) if app_.sensitive_enc else {}
    if request.method == "GET" and saved_sens:
        for k in ("aadhaar", "pan", "bank_holder", "bank_name", "bank_branch", "ifsc"):
            getattr(form, k).data = saved_sens.get(k)
    if form.validate_on_submit():
        submit = bool(request.form.get("submit_application"))
        uploaded = _uploaded(app_) | chosen_files(form)
        keep = {"account_no", "account_no_confirm"} if saved_sens.get("account_no") else set()
        missing = missing_required(form, keep) + [label for k, label in people.REQUIRED_DOCS.items()
                                                  if k not in uploaded]
        if not form.declaration.data:
            missing.append("the declaration tick-box")
        try:
            for category, f in save_files(form, folder="onboarding"):
                people.attach_application_file(app_, f, category)
            data, sens = split(form)
            if not sens.get("account_no"):                    # keep a previously saved account number
                sens["account_no"] = saved_sens.get("account_no", "")
            people.save_application(app_, {**jsonable(data), **sens}, submit=submit and not missing)
        except (people.PeopleError, StorageError) as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            if submit and missing:
                flash("Saved, but a few details are still needed before you can submit: " + ", ".join(missing) + ".",
                      "error")
                return redirect(url_for("onboarding.application", token=token))
            if submit:
                return redirect(url_for("onboarding.done"))
            flash("Saved. You can come back to this link to finish.", "success")
            return redirect(url_for("onboarding.application", token=token))
    return render_template("onboarding/form.html", form=form, email=app_.email, uploaded=_uploaded(app_),
                           has_account=bool(saved_sens.get("account_no")))


def _initial(saved: dict) -> dict:
    """Stored JSON → typed values the form fields can render."""
    from datetime import date
    from decimal import Decimal, InvalidOperation
    out = dict(saved)
    out.setdefault("previous_role", saved.get("designation"))      # older drafts used "designation"
    if saved.get("date_of_birth"):
        try:
            out["date_of_birth"] = date.fromisoformat(saved["date_of_birth"])
        except ValueError:
            out.pop("date_of_birth")
    for k, v in saved.items():
        if v in (None, ""):
            continue
        if k == "experience_years" or k.endswith("_score"):
            try:
                out[k] = Decimal(str(v))
            except InvalidOperation:
                out.pop(k)
        elif k.endswith("_year"):
            out[k] = int(v)
    return out


@bp.get("/done")
def done():
    return render_template("onboarding/done.html")
