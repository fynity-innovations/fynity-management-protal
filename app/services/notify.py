"""In-app notifications (+ optional email) — PRD §17.

Bodies never contain salary, identity or bank data; emails only point back to the portal.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from flask import current_app, has_request_context, url_for
from sqlalchemy import select, update

from app.extensions import db
from app.models import Notification, NotificationPreference, User


def _wants_email(user_id, ntype: str) -> bool:
    pref = db.session.get(NotificationPreference, (user_id, ntype))
    return True if pref is None else pref.email


def _employee_id(user):
    from app.models import Employee
    return db.session.scalar(select(Employee.id).where(Employee.user_id == user.id))


def notify(users, ntype: str, title: str, body: str | None = None, link: str | None = None,
           entity_type: str | None = None, entity_id: uuid.UUID | None = None, email: bool = True) -> int:
    """Create a notification for each user (User objects or ids). Returns the number created.

    The matching email is logged in the Mail history, and skipped when its category is switched off in
    Settings → Automatic emails (the in-app notification is always created)."""
    from app.services import outbox
    category = outbox.NOTIFY_CATEGORY.get(ntype)
    kind = {"task": "task", "meeting": "meeting", "trainer_assignment": "assignment",
            "reminders": "reminder"}.get(category or "", "notification")
    n = 0
    for u in users:
        user = u if isinstance(u, User) else db.session.get(User, u)
        if user is None or user.status in ("deactivated", "suspended"):
            continue
        db.session.add(Notification(user_id=user.id, type=ntype, title=title, body=body, link_url=link,
                                    entity_type=entity_type, entity_id=entity_id))
        n += 1
        if email and _wants_email(user.id, ntype) and user.status == "active":
            try:
                base = current_app.config.get("APP_BASE_URL", "").rstrip("/")
                full = f"{base}{link}" if link and link.startswith("/") else (link or base)
                first = (user.full_name or "").split()[0] if user.full_name else "there"
                message = f"Hello {first},\n\n{title}" + (f"\n\n{body}" if body else "")
                outbox.send(to=user.email, subject=title, message=message, kind=kind, trigger="auto",
                            category=category, button=("Open in the portal", full), badge="Notification",
                            employee_id=_employee_id(user))
            except Exception:  # noqa: BLE001 — never fail the business action because email is down
                current_app.logger.exception("notification email failed")
    return n


def notify_admins(ntype: str, title: str, body: str | None = None, link: str | None = None, **kw) -> int:
    # every founder, including those who haven't set their password yet (they'll see it on first sign-in)
    admins = db.session.scalars(select(User).where(User.role == "admin",
                                                   User.status.in_(("active", "pending_setup")))).all()
    return notify(admins, ntype, title, body, link, **kw)


def mark_all_read(user_id) -> int:
    return db.session.execute(update(Notification)
                              .where(Notification.user_id == user_id, Notification.is_read.is_(False))
                              .values(is_read=True, read_at=datetime.now(timezone.utc))).rowcount or 0


def unread_count(user_id) -> int:
    from sqlalchemy import func
    return db.session.scalar(select(func.count()).select_from(Notification)
                             .where(Notification.user_id == user_id, Notification.is_read.is_(False))) or 0
