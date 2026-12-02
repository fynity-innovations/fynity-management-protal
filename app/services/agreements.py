"""Agreements for projects / workshops / programs / events and for employees & trainers.

One current agreement per record. Admins edit it; each save is audit-logged on the parent record (so it shows in
that record's History tab) and each uploaded copy stays attached, newest first.
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select, text

from app.extensions import db
from app.models import Agreement, Employee, Engagement, File, FileLink
from app.services import audit
from app.services.storage import DOCUMENT_TYPES, save_upload
from app.utils.dates import today_ist

STATUS_LABELS = {"draft": "Draft", "sent": "Sent for signature", "signed": "Signed", "expired": "Expired",
                 "terminated": "Terminated"}
FIELDS = ["agreement_no", "title", "status", "signed_on", "valid_from", "valid_until", "amount", "payment_terms",
          "terms", "notes"]
EXPIRING_DAYS = 30


class AgreementError(Exception):
    pass


def parent(entity_type: str, entity_id: uuid.UUID):
    """The engagement or employee the agreement belongs to (None if missing / deleted)."""
    model = {"engagement": Engagement, "employee": Employee}.get(entity_type)
    if model is None:
        return None
    obj = db.session.get(model, entity_id)
    return None if obj is None or obj.deleted_at is not None else obj


def get(entity_type: str, entity_id: uuid.UUID) -> Agreement | None:
    return db.session.scalar(select(Agreement).where(Agreement.entity_type == entity_type,
                                                     Agreement.entity_id == entity_id))


def defaults(entity_type: str, obj) -> dict:
    """Pre-fill for a new agreement from the parent record."""
    if entity_type == "engagement":
        return {"title": f"{obj.type.title()} agreement – {obj.title}", "valid_from": obj.start_date,
                "valid_until": obj.end_date, "amount": obj.contract_value or None}
    kind = "Trainer" if obj.employee_type == "trainer" else "Employment"
    return {"title": f"{kind} agreement – {obj.full_name}", "valid_from": obj.joining_date,
            "valid_until": obj.expected_end_date}


def effective_status(ag: Agreement | None) -> str:
    """'missing' when there is none; a signed agreement past its end date counts as expired."""
    if ag is None:
        return "missing"
    if ag.status == "signed" and ag.valid_until and ag.valid_until < today_ist():
        return "expired"
    return ag.status


def expiring_soon(ag: Agreement | None) -> bool:
    return bool(ag and ag.status == "signed" and ag.valid_until
                and today_ist() <= ag.valid_until <= today_ist() + timedelta(days=EXPIRING_DAYS))


def documents(entity_type: str, entity_id: uuid.UUID) -> list:
    return db.session.execute(select(FileLink, File).join(File, File.id == FileLink.file_id).where(
        FileLink.entity_type == entity_type, FileLink.entity_id == entity_id, FileLink.category == "agreement",
        FileLink.deleted_at.is_(None)).order_by(FileLink.created_at.desc())).all()


def save(entity_type: str, entity_id: uuid.UUID, data: dict, upload=None, actor=None) -> Agreement:
    """Create or update the agreement. Raises AgreementError / StorageError; the caller commits."""
    if parent(entity_type, entity_id) is None:
        raise AgreementError("That record no longer exists.")
    data = {k: data.get(k) for k in FIELDS}
    for k in ("agreement_no", "title", "payment_terms", "terms", "notes"):
        data[k] = (data[k] or "").strip() or None
    if data["status"] not in STATUS_LABELS:
        raise AgreementError("Choose a valid status.")
    if data["amount"] is not None:
        data["amount"] = Decimal(data["amount"]).quantize(Decimal("0.01"))
        if data["amount"] < 0:
            raise AgreementError("Amount can't be negative.")
    if data["valid_from"] and data["valid_until"] and data["valid_until"] < data["valid_from"]:
        raise AgreementError("“Valid until” can't be before “Valid from”.")
    if data["status"] == "signed" and not data["signed_on"]:
        raise AgreementError("Enter the date the agreement was signed.")

    ag = get(entity_type, entity_id)
    created = ag is None
    if created:
        ag = Agreement(entity_type=entity_type, entity_id=entity_id, created_by=getattr(actor, "id", None))
        db.session.add(ag)
        before = {}
    else:
        before = audit.snapshot(ag, FIELDS + ["file_id"])
    for k, v in data.items():
        setattr(ag, k, v)
    ag.updated_by = getattr(actor, "id", None)

    if upload is not None and getattr(upload, "filename", ""):
        f = save_upload(upload, allowed=DOCUMENT_TYPES, folder="agreements", sensitivity="confidential", actor=actor)
        db.session.add(FileLink(file_id=f.id, entity_type=entity_type, entity_id=entity_id, category="agreement",
                                note=data["agreement_no"], created_by=getattr(actor, "id", None)))
        ag.file_id = f.id
    db.session.flush()

    old, new = audit.changes(before, audit.snapshot(ag, FIELDS + ["file_id"]))
    if created or new:
        audit.record("create_agreement" if created else "update_agreement", entity_type, entity_id,
                     module="agreements", old=old or None, new=new, actor=actor)
    return ag


def register() -> list[dict]:
    """Every active engagement and employee with its agreement (or none), for the Agreements page."""
    rows = db.session.execute(text("""
        SELECT * FROM (
          SELECT 'engagement' AS entity_type, e.id AS entity_id, e.type AS kind, e.code, e.title AS name,
                 c.name AS party, e.start_date, e.end_date, a.id AS ag_id, a.status, a.agreement_no, a.signed_on,
                 a.valid_from, a.valid_until, a.amount, a.file_id, a.updated_at
          FROM engagements e LEFT JOIN clients c ON c.id = e.client_id
          LEFT JOIN agreements a ON a.entity_type = 'engagement' AND a.entity_id = e.id
          WHERE e.deleted_at IS NULL AND e.archived_at IS NULL AND e.status <> 'cancelled'
          UNION ALL
          SELECT 'employee', p.id, p.employee_type, p.employee_code, p.full_name, p.designation, p.joining_date,
                 p.expected_end_date, a.id, a.status, a.agreement_no, a.signed_on, a.valid_from, a.valid_until,
                 a.amount, a.file_id, a.updated_at
          FROM employees p LEFT JOIN agreements a ON a.entity_type = 'employee' AND a.entity_id = p.id
          WHERE p.deleted_at IS NULL AND p.archived_at IS NULL AND p.status = 'active'
                AND p.employee_type <> 'founder'
        ) r ORDER BY (r.ag_id IS NOT NULL), r.entity_type, r.start_date DESC NULLS LAST, r.name""")).mappings().all()
    today = today_ist()
    out = []
    for r in rows:
        eff = "missing" if r["ag_id"] is None else (
            "expired" if r["status"] == "signed" and r["valid_until"] and r["valid_until"] < today else r["status"])
        soon = eff == "signed" and r["valid_until"] is not None and r["valid_until"] <= today + timedelta(days=EXPIRING_DAYS)
        out.append(dict(r, eff=eff, expiring=soon))
    return out


def filter_rows(rows: list[dict], kind: str = "", status: str = "", q: str = "") -> list[dict]:
    out = []
    for r in rows:
        eff, soon = r["eff"], r["expiring"]
        if kind == "people" and r["entity_type"] != "employee":
            continue
        if kind and kind != "people" and r["kind"] != kind:
            continue
        if status == "expiring" and not soon:
            continue
        if status == "pending" and eff not in ("draft", "sent"):
            continue
        if status and status not in ("expiring", "pending") and eff != status:
            continue
        if q and q.lower() not in " ".join(str(r[k] or "") for k in ("code", "name", "party", "agreement_no")).lower():
            continue
        out.append(r)
    return out
