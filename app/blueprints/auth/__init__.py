from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_user, logout_user

from app.blueprints.auth.forms import ForgotPasswordForm, LoginForm, NewPasswordForm
from app.extensions import db, limiter
from app.security import safe_next
from app.security.sessions import end_current_session, start_session
from app.services import accounts, audit

bp = Blueprint("auth", __name__)


def home_for(user) -> str:
    return url_for("dashboard.index") if user.role == "admin" else url_for("me.index")


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute; 50 per hour", methods=["POST"])
def login():
    if current_user.is_authenticated:
        return redirect(home_for(current_user))
    form = LoginForm()
    if form.validate_on_submit():
        result = accounts.authenticate(form.email.data, form.password.data)
        if result.user is None:
            flash(result.error, "error")
        else:
            start_session(result.user)
            login_user(result.user)
            db.session.commit()
            return redirect(safe_next(request.args.get("next")) or home_for(result.user))
    return render_template("auth/login.html", form=form)


@bp.post("/logout")
def logout():
    if current_user.is_authenticated:
        audit.record("logout", "user", current_user.id, module="auth")
        db.session.commit()
    end_current_session()
    logout_user()
    flash("You have been signed out.", "success")
    return redirect(url_for("auth.login"))


@bp.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("5 per minute; 20 per hour", methods=["POST"])
def forgot_password():
    form = ForgotPasswordForm()
    if form.validate_on_submit():
        accounts.request_password_reset(form.email.data)
        db.session.commit()
        flash("If that email belongs to an account, a link to set a new password is on its way. "
              "It expires in 1 hour.", "success")
        return redirect(url_for("auth.login"))
    return render_template("auth/forgot.html", form=form)


def _password_link(token: str, purpose: str):
    form = NewPasswordForm()
    found = accounts.token_user(token, purpose)
    if found is None:
        return render_template("auth/link_invalid.html", purpose=purpose), 410
    _, user = found
    if form.validate_on_submit():
        try:
            user = accounts.complete_password_link(token, purpose, form.password.data)
        except accounts.AccountError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Password saved. Sign in with your new password.", "success")
            return redirect(url_for("auth.login"))
    return render_template("auth/new_password.html", form=form, purpose=purpose, user=user)


@bp.route("/setup-password/<token>", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def setup_password(token: str):
    return _password_link(token, "password_setup")


@bp.route("/reset-password/<token>", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def reset_password(token: str):
    return _password_link(token, "password_reset")
