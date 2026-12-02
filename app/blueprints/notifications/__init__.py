"""Notification centre — every signed-in user sees only their own notifications."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select

from app.blueprints.auth.forms import EmptyForm
from app.extensions import db
from app.models import Notification
from app.security import safe_next
from app.services.notify import mark_all_read

bp = Blueprint("notifications", __name__, url_prefix="/notifications")


@bp.get("/")
def index():
    show = request.args.get("show") or "all"
    stmt = select(Notification).where(Notification.user_id == current_user.id)
    if show == "unread":
        stmt = stmt.where(Notification.is_read.is_(False))
    page = db.paginate(stmt.order_by(Notification.created_at.desc()), per_page=30, error_out=False)
    return render_template("notifications/index.html", page=page, show=show, empty=EmptyForm())


@bp.get("/<uuid:nid>/open")
def open_(nid: uuid.UUID):
    n = db.session.get(Notification, nid)
    if n is None or n.user_id != current_user.id:
        abort(404)
    if not n.is_read:
        n.is_read, n.read_at = True, datetime.now(timezone.utc)
        db.session.commit()
    return redirect(safe_next(n.link_url) or url_for("notifications.index"))


@bp.post("/read-all")
def read_all():
    if not EmptyForm().validate_on_submit():
        abort(400)
    mark_all_read(current_user.id)
    db.session.commit()
    return redirect(url_for("notifications.index"))
