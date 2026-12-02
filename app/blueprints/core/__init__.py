from flask import Blueprint, jsonify, redirect, url_for
from flask_login import current_user
from sqlalchemy import text

from app.extensions import db

bp = Blueprint("core", __name__)


@bp.get("/")
def index():
    """Send each user to their home: admins → dashboard, employees → /me (login is enforced globally)."""
    return redirect(url_for("dashboard.index" if current_user.role == "admin" else "me.index"))


@bp.get("/healthz")
def healthz():
    """Liveness + DB check for the hosting platform."""
    try:
        db.session.execute(text("SELECT 1"))
        return jsonify(status="ok", database="ok")
    except Exception:  # noqa: BLE001 — report, don't leak details
        return jsonify(status="error", database="unreachable"), 503
