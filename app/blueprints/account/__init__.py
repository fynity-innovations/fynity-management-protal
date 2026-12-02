"""My account: change password, active sessions, recent sign-ins. Same for admins and employees."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select

from app.blueprints.auth.forms import ChangePasswordForm, EmptyForm
from app.extensions import db
from app.models import LoginHistory, UserSession
from app.security import safe_next
from app.security.sessions import current_record, revoke_all
from app.services import accounts, audit

bp = Blueprint("account", __name__, url_prefix="/account")


def _page(form=None):
    now = datetime.now(timezone.utc)
    sessions = db.session.scalars(
        select(UserSession)
        .where(UserSession.user_id == current_user.id, UserSession.revoked_at.is_(None), UserSession.expires_at > now)
        .order_by(UserSession.last_seen_at.desc())).all()
    history = db.session.scalars(
        select(LoginHistory).where(LoginHistory.user_id == current_user.id)
        .order_by(LoginHistory.occurred_at.desc()).limit(10)).all()
    current = current_record()
    from app.blueprints.employees.forms import PhotoForm
    return render_template("account/index.html", form=form or ChangePasswordForm(), sessions=sessions,
                           history=history, current_id=current.id if current else None, empty=EmptyForm(),
                           photo_form=PhotoForm())


@bp.post("/profile")
def profile():
    """Admins: name shown in the portal, designation, LinkedIn, GitHub and a short bio."""
    if not EmptyForm().validate_on_submit():
        abort(400)
    import re
    fields = {"full_name": 120, "designation": 120, "linkedin_url": 200, "github_url": 200, "phone": 20, "bio": 600}
    before = audit.snapshot(current_user, list(fields))
    for k, n in fields.items():
        v = (request.form.get(k) or "").strip()[:n]
        if k in ("linkedin_url", "github_url") and v and not re.match(r"^https?://", v):
            v = "https://" + v
        if k == "full_name" and not v:
            flash("Your name can't be empty.", "error")
            return redirect(url_for("account.index"))
        setattr(current_user, k, v or None if k != "full_name" else v)
    old, new = audit.changes(before, audit.snapshot(current_user, list(fields)))
    if new:
        audit.record("update", "user", current_user.id, module="account", old=old, new=new, reason="Profile updated")
    db.session.commit()
    flash("Profile saved.", "success")
    return redirect(url_for("account.index"))


@bp.post("/photo")
def photo():
    """Change your own profile picture (DP). Employees' photo lives on their employee record."""
    from app.blueprints.employees.forms import PhotoForm
    from app.services import people
    from app.services.storage import IMAGE_TYPES, StorageError, save_upload
    form = PhotoForm()
    up = form.photo.data if form.validate_on_submit() else None
    if not (up and getattr(up, "filename", "")):
        flash("Choose a photo to upload.", "error")
        return redirect(safe_next(request.form.get("next")) or url_for("account.index"))
    try:
        f = save_upload(up, allowed=IMAGE_TYPES, folder="avatars", sensitivity="internal", actor=current_user)
        emp = people.employee_for_user(current_user)
        if emp is not None:
            people.set_photo(emp, f, current_user)
        else:
            current_user.avatar_file_id = f.id
            audit.record("update", "user", current_user.id, module="account", new={"avatar_file_id": f.id},
                         reason="Profile photo changed")
    except StorageError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        db.session.commit()
        flash("Profile photo updated.", "success")
    from app.security import safe_next
    return redirect(safe_next(request.form.get("next")) or url_for("account.index"))


@bp.get("/")
def index():
    if current_user.must_change_password:
        flash("Please choose a new password before continuing.", "warning")
    return _page()


@bp.post("/password")
def change_password():
    form = ChangePasswordForm()
    if form.validate_on_submit():
        current = current_record()
        try:
            accounts.change_password(current_user, form.current.data, form.password.data,
                                     keep_session_id=current.id if current else None)
        except accounts.AccountError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Password changed. Your other sessions were signed out.", "success")
            return redirect(url_for("account.index"))
    return _page(form)


@bp.post("/sessions/<uuid:session_id>/revoke")
def revoke_session(session_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    rec = db.session.get(UserSession, session_id)
    if rec is None or rec.user_id != current_user.id:
        abort(404)
    rec.revoked_at = datetime.now(timezone.utc)
    audit.record("revoke_session", "user", current_user.id, module="auth", refs={"session_id": session_id})
    db.session.commit()
    flash("Session signed out.", "success")
    return redirect(url_for("account.index"))


@bp.post("/sessions/revoke-others")
def revoke_other_sessions():
    if not EmptyForm().validate_on_submit():
        abort(400)
    current = current_record()
    n = revoke_all(current_user.id, except_id=current.id if current else None)
    audit.record("revoke_all_sessions", "user", current_user.id, module="auth", refs={"count": n})
    db.session.commit()
    flash(f"Signed out of {n} other session(s).", "success")
    return redirect(url_for("account.index"))
