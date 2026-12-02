"""Admin: users & access, activity log. Every route is admin-only (all three founders equally)."""
from __future__ import annotations

import uuid

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import or_, select

from app.blueprints.auth.forms import EmptyForm, ReasonForm, UserEditForm
from app.extensions import db
from app.models import ActivityLog, User
from app.security.decorators import require_admin
from app.services import accounts

bp = Blueprint("settings", __name__, url_prefix="/settings")
bp.before_request(require_admin)


def _user_or_404(user_id: uuid.UUID) -> User:
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)
    return user


# ------------------------------------------------------------------ users

@bp.get("/users")
def users():
    role = request.args.get("role")
    stmt = select(User).order_by(User.role, User.full_name)
    if role in ("admin", "employee"):
        stmt = stmt.where(User.role == role)
    return render_template("settings/users.html", users=db.session.scalars(stmt).all(), role=role,
                           empty=EmptyForm(), reason_form=ReasonForm())


@bp.route("/users/<uuid:user_id>/edit", methods=["GET", "POST"])
def edit_user(user_id: uuid.UUID):
    user = _user_or_404(user_id)
    form = UserEditForm(obj=user)
    if form.validate_on_submit():
        try:
            accounts.update_profile(user, current_user, full_name=form.full_name.data, email=form.email.data,
                                    phone=form.phone.data)
        except accounts.AccountError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(f"Saved {user.full_name}.", "success")
            return redirect(url_for("settings.users"))
    return render_template("settings/user_edit.html", form=form, user=user)


@bp.post("/users/<uuid:user_id>/send-link")
def send_link(user_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    user = _user_or_404(user_id)
    if user.status in ("suspended", "deactivated"):
        flash("Reactivate the account before sending a link.", "error")
        return redirect(url_for("settings.users"))
    purpose = "password_setup" if user.status == "pending_setup" else "password_reset"
    accounts.issue_password_link(user, purpose, actor=current_user)
    db.session.commit()
    kind = "set-up" if purpose == "password_setup" else "reset"
    flash(f"Password {kind} link emailed to {user.email}.", "success")
    return redirect(url_for("settings.users"))


@bp.post("/users/<uuid:user_id>/deactivate")
def deactivate_user(user_id: uuid.UUID):
    form = ReasonForm()
    user = _user_or_404(user_id)
    if not form.validate_on_submit():
        flash("A reason is required to deactivate an account.", "error")
        return redirect(url_for("settings.users"))
    try:
        accounts.deactivate(user, current_user, form.reason.data)
    except accounts.AccountError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        db.session.commit()
        flash(f"{user.full_name} was deactivated and signed out everywhere.", "success")
    return redirect(url_for("settings.users"))


@bp.post("/users/<uuid:user_id>/reactivate")
def reactivate_user(user_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    user = _user_or_404(user_id)
    accounts.reactivate(user, current_user)
    db.session.commit()
    flash(f"{user.full_name} was reactivated.", "success")
    return redirect(url_for("settings.users"))


# ------------------------------------------------------------------ activity log

@bp.get("/activity")
def activity():
    """Activity log and sign-ins, day by day: the chosen date (today by default) and the day before."""
    from datetime import datetime, timedelta

    from app.models import LoginHistory
    from app.utils.dates import IST, today_ist
    from app.utils.params import as_date

    module = request.args.get("module") or None
    action = request.args.get("action") or None
    actor = request.args.get("actor") or None
    q = (request.args.get("q") or "").strip()
    view = request.args.get("view") if request.args.get("view") in ("activity", "logins") else "activity"
    all_dates = request.args.get("date") == "all"
    day = as_date(request.args.get("date")) or today_ist()
    if day > today_ist():
        day = today_ist()
    lo = datetime.combine(day - timedelta(days=1), datetime.min.time(), IST)
    hi = datetime.combine(day + timedelta(days=1), datetime.min.time(), IST)

    stmt = select(ActivityLog).order_by(ActivityLog.occurred_at.desc(), ActivityLog.id.desc())
    if not all_dates:
        stmt = stmt.where(ActivityLog.occurred_at >= lo, ActivityLog.occurred_at < hi)
    if module:
        stmt = stmt.where(ActivityLog.module == module)
    if action:
        stmt = stmt.where(ActivityLog.action == action)
    actor_id = None
    if actor:
        try:
            actor_id = uuid.UUID(actor)
            stmt = stmt.where(ActivityLog.actor_user_id == actor_id)
        except ValueError:
            pass
    if q:
        try:
            stmt = stmt.where(ActivityLog.entity_id == uuid.UUID(q))
        except ValueError:
            stmt = stmt.where(or_(ActivityLog.entity_type.ilike(f"%{q}%"), ActivityLog.reason.ilike(f"%{q}%")))
    page = db.paginate(stmt, per_page=100, error_out=False)

    logins_q = select(LoginHistory).order_by(LoginHistory.occurred_at.desc())
    if not all_dates:
        logins_q = logins_q.where(LoginHistory.occurred_at >= lo, LoginHistory.occurred_at < hi)
    if actor_id:
        logins_q = logins_q.where(LoginHistory.user_id == actor_id)
    logins = db.session.scalars(logins_q.limit(500)).all()

    modules = db.session.scalars(select(ActivityLog.module).distinct().order_by(ActivityLog.module)).all()
    actions = db.session.scalars(select(ActivityLog.action).distinct().order_by(ActivityLog.action)).all()
    admins = db.session.scalars(select(User).order_by(User.full_name)).all()
    days = [day, day - timedelta(days=1)]
    counts = {d: {"activity": 0, "ok": 0, "failed": 0, "people": set()} for d in days}
    for log in page.items:
        d = log.occurred_at.astimezone(IST).date()
        if d in counts:
            counts[d]["activity"] += 1
    for lg in logins:
        d = lg.occurred_at.astimezone(IST).date()
        if d in counts:
            counts[d]["ok" if lg.success else "failed"] += 1
            if lg.success and lg.user_id:
                counts[d]["people"].add(lg.user_id)
    f = {"module": module, "action": action, "actor": actor, "q": q}
    return render_template("settings/activity.html", page=page, modules=modules, actions=actions, admins=admins,
                           user_names={u.id: u.full_name for u in admins}, f=f, view=view, logins=logins,
                           day=day, days=days, counts=counts, all_dates=all_dates, today=today_ist(),
                           prev_day=day - timedelta(days=1), next_day=day + timedelta(days=1))


# Company, bank accounts, lists and number series live in their own module (same blueprint, same admin guard).
from app.blueprints.settings import config_views  # noqa: E402,F401
from app.blueprints.settings import mail_views  # noqa: E402,F401
