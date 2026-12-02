"""Login loader + deny-by-default access control.

Every endpoint requires a signed-in user unless it is listed in PUBLIC_ENDPOINTS.
Admin areas additionally call `require_admin` (see decorators.py) at blueprint level.
"""
from __future__ import annotations

import uuid

from flask import Flask, redirect, request, url_for
from flask_login import current_user

from app.extensions import db, login_manager

PUBLIC_ENDPOINTS = {
    "auth.login", "auth.forgot_password", "auth.reset_password", "auth.setup_password",
    "core.healthz", "static",
}
# Reachable while a password change is being forced
PASSWORD_CHANGE_ENDPOINTS = {"account.index", "account.change_password", "auth.logout", "static"}


@login_manager.user_loader
def load_user(user_id: str):
    from app.models import User
    from app.security.sessions import current_record, touch

    rec = current_record()
    try:
        if rec is None or rec.user_id != uuid.UUID(user_id):
            return None
    except ValueError:
        return None
    user = db.session.get(User, rec.user_id)
    if user is None or user.status != "active":
        return None
    touch(rec)
    return user


def safe_next(target: str | None) -> str | None:
    """Only allow same-site relative redirects."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return None


def init_access_control(app: Flask) -> None:
    login_manager.login_view = "auth.login"
    login_manager.session_protection = None    # handled by our own session registry

    @app.before_request
    def enforce_login():
        endpoint = request.endpoint or ""
        if endpoint in PUBLIC_ENDPOINTS or endpoint.startswith(("onboarding.", "public.")):
            return None
        if not current_user.is_authenticated:
            nxt = request.full_path.rstrip("?") if request.method == "GET" else None
            return redirect(url_for("auth.login", next=nxt))
        if current_user.must_change_password and endpoint not in PASSWORD_CHANGE_ENDPOINTS:
            return redirect(url_for("account.index", _anchor="password"))
        return None
