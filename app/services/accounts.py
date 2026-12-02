"""Sign-in, password links and account status changes. All three admins have identical powers here."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from flask import request, url_for
from sqlalchemy import func, select, update

from app.extensions import db
from app.models import AuthToken, LoginHistory, User
from app.security.passwords import hash_password, needs_rehash, password_problems, verify_password
from app.security.sessions import revoke_all
from app.security.tokens import hash_token, new_token
from app.services import audit
from app.services.mailer import send_email

LOCK_AFTER_FAILURES = 5
LOCK_DURATION = timedelta(minutes=15)
LINK_TTL = {"password_setup": timedelta(hours=72), "password_reset": timedelta(hours=1)}

GENERIC_LOGIN_ERROR = "Incorrect email or password."


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AccountError(ValueError):
    pass


@dataclass
class LoginResult:
    user: User | None = None
    error: str | None = None


def _find_user(email: str) -> User | None:
    return db.session.scalar(select(User).where(User.email == email.strip()))


def _history(email: str, user: User | None, success: bool, reason: str | None = None) -> None:
    db.session.add(LoginHistory(
        user_id=user.id if user else None, email_attempted=email.strip()[:254], success=success,
        failure_reason=reason, ip=request.remote_addr, user_agent=(request.user_agent.string or "")[:300]))


# ------------------------------------------------------------------ sign-in

def authenticate(email: str, password: str) -> LoginResult:
    user = _find_user(email)
    if user is None:
        verify_password(None, password)                 # equalise timing
        _history(email, None, False, "unknown_email")
        db.session.commit()
        return LoginResult(error=GENERIC_LOGIN_ERROR)

    if user.locked_until and user.locked_until > _now():
        _history(email, user, False, "locked")
        db.session.commit()
        return LoginResult(error="Too many failed attempts. Try again in 15 minutes or reset your password.")

    if not verify_password(user.password_hash, password):
        user.failed_login_count += 1
        reason = "bad_password"
        if user.failed_login_count >= LOCK_AFTER_FAILURES:
            user.locked_until = _now() + LOCK_DURATION
            user.failed_login_count = 0
            reason = "bad_password_locked"
            audit.record("lock", "user", user.id, module="auth", actor=user,
                         reason=f"{LOCK_AFTER_FAILURES} failed sign-in attempts")
        _history(email, user, False, reason)
        db.session.commit()
        return LoginResult(error=GENERIC_LOGIN_ERROR)

    if user.status != "active":
        _history(email, user, False, f"status_{user.status}")
        db.session.commit()
        return LoginResult(error="This account is not active. Contact one of the administrators.")

    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = _now()
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    _history(email, user, True)
    audit.record("login", "user", user.id, module="auth", actor=user)
    return LoginResult(user=user)          # caller starts the session and commits


# ------------------------------------------------------------------ password links

def issue_password_link(user: User, purpose: str, actor: User | None = None) -> str:
    """Create a single-use link (older unused links of the same kind stop working) and email it."""
    if purpose not in LINK_TTL:
        raise AccountError(f"Unknown link purpose {purpose}")
    db.session.execute(update(AuthToken)
                       .where(AuthToken.user_id == user.id, AuthToken.purpose == purpose, AuthToken.used_at.is_(None))
                       .values(used_at=_now()))
    raw, digest = new_token()
    db.session.add(AuthToken(user_id=user.id, email=user.email, purpose=purpose, token_hash=digest,
                             expires_at=_now() + LINK_TTL[purpose]))
    endpoint = "auth.setup_password" if purpose == "password_setup" else "auth.reset_password"
    link = url_for(endpoint, token=raw, _external=True)
    hours = int(LINK_TTL[purpose].total_seconds() // 3600)
    subject = "Set up your Fynity Portal password" if purpose == "password_setup" else "Reset your Fynity Portal password"
    send_email(user.email, subject, purpose, user=user, link=link, hours=hours)
    audit.record("send_" + purpose, "user", user.id, module="auth", actor=actor)
    return link


def request_password_reset(email: str) -> None:
    """Always behaves the same whether or not the email exists (no account enumeration)."""
    user = _find_user(email)
    if user is None or user.status in ("suspended", "deactivated"):
        return
    issue_password_link(user, "password_setup" if user.status == "pending_setup" else "password_reset", actor=user)


def token_user(raw: str, purpose: str, lock: bool = False) -> tuple[AuthToken, User] | None:
    stmt = select(AuthToken).where(AuthToken.token_hash == hash_token(raw), AuthToken.purpose == purpose)
    if lock:
        stmt = stmt.with_for_update()
    tok = db.session.scalar(stmt)
    if tok is None or tok.used_at is not None or tok.expires_at <= _now():
        return None
    user = db.session.get(User, tok.user_id)
    if user is None or user.status in ("suspended", "deactivated"):
        return None
    return tok, user


def complete_password_link(raw: str, purpose: str, new_password: str) -> User:
    found = token_user(raw, purpose, lock=True)
    if found is None:
        raise AccountError("This link is invalid or has expired. Ask for a new one.")
    tok, user = found
    problems = password_problems(new_password, user.email)
    if problems:
        raise AccountError(" ".join(problems))
    tok.used_at = _now()
    _set_password(user, new_password)
    if user.status == "pending_setup":
        user.status = "active"
    audit.record("password_set" if purpose == "password_setup" else "password_reset", "user", user.id,
                 module="auth", actor=user)
    return user


def change_password(user: User, current: str, new_password: str, keep_session_id=None) -> None:
    if not verify_password(user.password_hash, current):
        raise AccountError("Your current password is incorrect.")
    problems = password_problems(new_password, user.email)
    if problems:
        raise AccountError(" ".join(problems))
    if verify_password(user.password_hash, new_password):
        raise AccountError("Choose a password different from the current one.")
    _set_password(user, new_password, keep_session_id)
    audit.record("password_change", "user", user.id, module="auth", actor=user)


def _set_password(user: User, new_password: str, keep_session_id=None) -> None:
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    user.failed_login_count = 0
    user.locked_until = None
    revoke_all(user.id, except_id=keep_session_id)      # sign out everywhere else


# ------------------------------------------------------------------ admin actions on accounts

def active_admin_count() -> int:
    return db.session.scalar(select(func.count()).select_from(User)
                             .where(User.role == "admin", User.status.in_(("active", "pending_setup")))) or 0


def deactivate(target: User, actor: User, reason: str) -> None:
    if target.id == actor.id:
        raise AccountError("You can't deactivate your own account.")
    if not reason.strip():
        raise AccountError("A reason is required.")
    if target.role == "admin" and active_admin_count() <= 1:
        raise AccountError("At least one administrator must remain.")
    old = audit.snapshot(target, ["status"])
    target.status = "deactivated"
    revoke_all(target.id)
    audit.record("deactivate", "user", target.id, module="settings", old=old, new={"status": "deactivated"},
                 reason=reason.strip(), actor=actor)


def reactivate(target: User, actor: User) -> None:
    old = audit.snapshot(target, ["status"])
    target.status = "active" if target.password_hash else "pending_setup"
    target.locked_until = None
    target.failed_login_count = 0
    audit.record("reactivate", "user", target.id, module="settings", old=old, new={"status": target.status},
                 actor=actor)


def update_profile(target: User, actor: User, *, full_name: str, email: str, phone: str | None) -> None:
    email = email.strip().lower()
    clash = db.session.scalar(select(User.id).where(User.email == email, User.id != target.id))
    if clash:
        raise AccountError("Another account already uses this email.")
    fields = ["full_name", "email", "phone"]
    before = audit.snapshot(target, fields)
    target.full_name, target.email, target.phone = full_name.strip(), email, (phone or "").strip() or None
    old, new = audit.changes(before, audit.snapshot(target, fields))
    if new:
        audit.record("update", "user", target.id, module="settings", old=old, new=new, actor=actor)

