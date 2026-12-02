"""Server-side session registry (user_sessions).

The signed Flask cookie only carries a random session id; its hash must match an unrevoked, unexpired row.
That lets us list active sessions and revoke them ("log out all devices"), and every password change
or account deactivation kills existing sessions immediately.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from flask import current_app, request, session
from sqlalchemy import select, update

from app.extensions import db
from app.security.tokens import hash_token, new_token

SESSION_KEY = "sid"
TOUCH_EVERY = timedelta(minutes=5)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def start_session(user) -> None:
    from app.models import UserSession

    session.clear()                         # new session id on login (prevents fixation)
    raw, digest = new_token()
    db.session.add(UserSession(
        user_id=user.id,
        session_hash=digest,
        ip=request.remote_addr,
        user_agent=(request.user_agent.string or "")[:300],
        expires_at=_now() + current_app.config["PERMANENT_SESSION_LIFETIME"],
    ))
    session[SESSION_KEY] = raw
    session.permanent = True


def current_record():
    """The UserSession row for this request, or None if missing/revoked/expired."""
    from app.models import UserSession

    raw = session.get(SESSION_KEY)
    if not raw:
        return None
    rec = db.session.scalar(select(UserSession).where(UserSession.session_hash == hash_token(raw)))
    if rec is None or rec.revoked_at is not None or rec.expires_at <= _now():
        return None
    return rec


def touch(rec) -> None:
    if _now() - rec.last_seen_at > TOUCH_EVERY:
        rec.last_seen_at = _now()
        db.session.commit()


def end_current_session() -> None:
    rec = current_record()
    if rec is not None:
        rec.revoked_at = _now()
        db.session.commit()
    session.clear()


def revoke_all(user_id: uuid.UUID, except_id: uuid.UUID | None = None) -> int:
    from app.models import UserSession

    stmt = (update(UserSession)
            .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
            .values(revoked_at=_now()))
    if except_id is not None:
        stmt = stmt.where(UserSession.id != except_id)
    return db.session.execute(stmt).rowcount or 0
