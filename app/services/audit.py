"""Audit trail (PRD §19). Every important action calls `record(...)` in the same DB transaction as the change.

Sensitive values (passwords, encrypted fields, token hashes) are never written to the log.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable

from flask import g, has_request_context, request
from flask_login import current_user

from app.extensions import db
from app.models import ActivityLog

_SECRET_SUFFIXES = ("_enc", "_hash")
_SECRET_NAMES = {"password", "password_hash", "token", "totp_secret_enc"}


def _is_secret(name: str) -> bool:
    return name in _SECRET_NAMES or name.endswith(_SECRET_SUFFIXES)


def _jsonable(value: Any) -> Any:
    if isinstance(value, (uuid.UUID, Decimal)):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return "<binary>"
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def snapshot(obj, fields: Iterable[str] | None = None) -> dict:
    """Column values of a model instance, minus secrets."""
    names = fields or [c.key for c in obj.__table__.columns]
    return {n: _jsonable(getattr(obj, n)) for n in names if not _is_secret(n)}


def changes(old: dict, new: dict) -> tuple[dict, dict]:
    """Only the keys whose values differ: (old_subset, new_subset)."""
    keys = [k for k in new if old.get(k) != new.get(k)]
    return {k: old.get(k) for k in keys}, {k: new.get(k) for k in keys}


def record(action: str, entity_type: str, entity_id: uuid.UUID | None = None, *, module: str,
           old: dict | None = None, new: dict | None = None, reason: str | None = None,
           refs: dict | None = None, actor=None) -> ActivityLog:
    """Add an audit row to the current session. The caller commits."""
    if actor is None and has_request_context() and current_user and current_user.is_authenticated:
        actor = current_user
    log = ActivityLog(
        actor_user_id=getattr(actor, "id", None),
        actor_name=getattr(actor, "full_name", None),
        ip=request.remote_addr if has_request_context() else None,
        request_id=g.get("request_id") if has_request_context() else None,
        module=module,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        old_values={k: v for k, v in _jsonable(old).items() if not _is_secret(k)} if old else None,
        new_values={k: v for k, v in _jsonable(new).items() if not _is_secret(k)} if new else None,
        reason=reason,
        related_refs=_jsonable(refs) if refs else None,
    )
    db.session.add(log)
    return log


# ------------------------------------------------------------------ human-readable descriptions

_PHRASES = {
    "login": "signed in", "logout": "signed out", "lock": "was locked out after failed sign-ins",
    "password_set": "set up their password", "password_reset": "reset their password",
    "password_change": "changed their password",
    "send_password_setup": "sent a password set-up link to {target}",
    "send_password_reset": "sent a password reset link to {target}",
    "deactivate": "deactivated {target}", "reactivate": "reactivated {target}",
    "update": "updated {target}", "create": "created {target}",
    "revoke_session": "signed out one of their sessions", "revoke_all_sessions": "signed out their other devices",
    "archive": "archived a {target}", "restore": "restored a {target}",
    "receive_payment": "recorded a payment on a {target}", "reverse_payment": "reversed a payment on a {target}",
    "add_phase": "added a payment phase to a {target}", "update_phase": "changed a payment phase on a {target}",
    "delete_phase": "deleted a payment phase from a {target}",
    "add_section": "added a section to a {target}", "update_section": "edited a section of a {target}",
    "remove_section": "removed a section from a {target}",
    "add_member": "assigned someone to a {target}", "remove_member": "removed someone from a {target}",
    "progress_update": "posted a progress update on a {target}",
    "post": "posted a ledger entry", "reverse": "reversed a ledger entry",
    "add_contact": "added a contact to a {target}", "update_contact": "updated a contact of a {target}",
    "remove_contact": "removed a contact from a {target}", "log_interaction": "logged an interaction with a {target}",
    "create_invite": "created a registration link", "revoke_invite": "revoked a registration link",
    "submit_application": "submitted a registration", "approve": "approved a {target}", "reject": "rejected a {target}",
    "issue": "issued an invoice", "cancel": "cancelled a {target}", "email": "emailed an invoice",
    "create_draft": "drafted an invoice", "publish": "published a {target}", "mark_paid": "marked a payslip paid",
    "approve_claim": "approved an expense claim", "reject_claim": "rejected an expense claim",
    "reimburse": "paid out reimbursements", "request_leave": "requested leave", "approve_leave": "approved leave",
    "reject_leave": "rejected leave", "generate_payroll": "generated payroll", "export": "exported a report",
    "salary_revision": "updated a salary", "view_sensitive": "viewed protected details of an {target}",
}


def describe(log, names: dict | None = None) -> str:
    """'Roshan sent a password set-up link to Eswar' — used on the dashboard and activity log."""
    names = names or {}
    actor = log.actor_name or "System"
    if log.entity_type == "user" and log.entity_id in names:
        target = names[log.entity_id]
    else:
        target = f"{log.entity_type.replace('_', ' ')}"
    phrase = _PHRASES.get(log.action, log.action.replace("_", " ") + " {target}")
    return f"{actor} {phrase.format(target=target)}"
