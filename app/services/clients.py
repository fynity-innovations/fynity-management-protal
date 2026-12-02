"""Clients (colleges, companies, government), contacts, interactions and vendors.

Duplicate protection (PRD §13 "reuse existing client records"):
  * hard block  — same GSTIN as an existing record (DB unique index too)
  * soft warning — similar name (pg_trgm), same email or same phone; the admin must confirm "create anyway"
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from sqlalchemy import func, or_, select, update

from app.extensions import db
from app.models import Client, ClientContact, ClientInteraction, Vendor
from app.services import audit
from app.services.numbering import next_number
from app.utils.india import state_from_gstin, state_name

SIMILARITY_THRESHOLD = 0.45
_NOISE_WORDS = {"the", "of", "and", "pvt", "private", "ltd", "limited", "llp", "inc", "co", "company"}

CLIENT_FIELDS = ["name", "org_type", "website", "email", "phone", "alt_phone", "address_line1", "address_line2",
                 "city", "state", "state_code", "pincode", "gstin", "pan", "notes", "is_active"]
CONTACT_FIELDS = ["name", "designation", "contact_role", "email", "phone", "alt_phone", "is_primary", "notes"]
VENDOR_FIELDS = ["name", "email", "phone", "address", "gstin", "pan", "notes", "is_active"]


class ClientError(ValueError):
    pass


@dataclass
class Duplicate:
    id: uuid.UUID
    name: str
    code: str | None
    reason: str


def normalize_name(name: str) -> str:
    text = name.lower().replace("&", " and ")
    words = re.sub(r"[^a-z0-9]+", " ", text).split()
    return " ".join(w for w in words if w not in _NOISE_WORDS) or " ".join(words)


def _clean(data: dict, fields: list[str]) -> dict:
    out = {}
    for k in fields:
        if k not in data:
            continue
        v = data[k]
        out[k] = (v.strip() or None) if isinstance(v, str) else v
    if out.get("email"):
        out["email"] = out["email"].lower()
    return out


def _find_duplicates(model, data: dict, exclude_id: uuid.UUID | None) -> list[Duplicate]:
    norm = normalize_name(data["name"])
    conds = [func.similarity(model.normalized_name, norm) >= SIMILARITY_THRESHOLD]
    if data.get("email"):
        conds.append(func.lower(model.email) == data["email"])
    if data.get("phone"):
        conds.append(model.phone == data["phone"])
    if data.get("gstin"):
        conds.append(model.gstin == data["gstin"])
    stmt = (select(model, func.similarity(model.normalized_name, norm).label("sim"))
            .where(model.deleted_at.is_(None), or_(*conds))
            .order_by(func.similarity(model.normalized_name, norm).desc()).limit(5))
    if exclude_id:
        stmt = stmt.where(model.id != exclude_id)
    found = []
    for row, sim in db.session.execute(stmt):
        if data.get("gstin") and row.gstin == data["gstin"]:
            reason = "same GSTIN"
        elif data.get("email") and (row.email or "").lower() == data["email"]:
            reason = "same email"
        elif data.get("phone") and row.phone == data["phone"]:
            reason = "same phone"
        else:
            reason = f"similar name ({int(sim * 100)}% match)"
        found.append(Duplicate(row.id, row.name, getattr(row, "client_code", None), reason))
    return found


def find_client_duplicates(data: dict, exclude_id=None) -> list[Duplicate]:
    return _find_duplicates(Client, _clean(data, CLIENT_FIELDS), exclude_id)


def find_vendor_duplicates(data: dict, exclude_id=None) -> list[Duplicate]:
    return _find_duplicates(Vendor, _clean(data, VENDOR_FIELDS), exclude_id)


def _guard(dupes: list[Duplicate], confirmed: bool) -> None:
    if any(d.reason == "same GSTIN" for d in dupes):
        raise ClientError("A record with this GSTIN already exists. Open that record instead of creating a new one.")
    if dupes and not confirmed:
        raise PossibleDuplicate(dupes)


class PossibleDuplicate(ClientError):
    def __init__(self, dupes: list[Duplicate]):
        super().__init__("Possible duplicate")
        self.dupes = dupes


# ------------------------------------------------------------------ clients

def save_client(client: Client | None, data: dict, actor, confirmed_not_duplicate: bool = False) -> Client:
    values = _clean(data, CLIENT_FIELDS)
    if values.get("gstin"):
        gst_state = state_from_gstin(values["gstin"])
        if values.get("state_code") and gst_state and values["state_code"] != gst_state:
            raise ClientError(f"The GSTIN belongs to {state_name(gst_state)}, but the state selected is "
                              f"{state_name(values['state_code'])}.")
        values["state_code"] = values.get("state_code") or gst_state
    values["state"] = state_name(values.get("state_code"))

    creating = client is None
    old_name = None if creating else client.name
    needs_check = creating or values["name"] != old_name or values.get("gstin") != client.gstin \
        or values.get("email") != client.email or values.get("phone") != client.phone
    if needs_check:
        _guard(find_client_duplicates(values, None if creating else client.id), confirmed_not_duplicate)

    if creating:
        client = Client(client_code=next_number("CLIENT"), created_by=actor.id)
        db.session.add(client)
        before = {}
    else:
        before = audit.snapshot(client, CLIENT_FIELDS)
    for k, v in values.items():
        setattr(client, k, v)
    client.normalized_name = normalize_name(client.name)
    client.updated_by = actor.id
    db.session.flush()
    after = audit.snapshot(client, CLIENT_FIELDS)
    if creating:
        audit.record("create", "client", client.id, module="clients", new=after, actor=actor,
                     reason="Confirmed not a duplicate" if confirmed_not_duplicate else None)
    else:
        old, new = audit.changes(before, after)
        if new:
            audit.record("update", "client", client.id, module="clients", old=old, new=new, actor=actor)
    return client


def set_client_active(client: Client, active: bool, actor) -> None:
    if client.is_active == active:
        return
    client.is_active = active
    client.updated_by = actor.id
    audit.record("reactivate" if active else "archive", "client", client.id, module="clients", actor=actor,
                 old={"is_active": not active}, new={"is_active": active})


# ------------------------------------------------------------------ contacts (logged on the client's timeline)

def save_contact(client: Client, contact: ClientContact | None, data: dict, actor) -> ClientContact:
    values = _clean(data, CONTACT_FIELDS)
    creating = contact is None
    if creating:
        contact = ClientContact(client_id=client.id, created_by=actor.id)
        db.session.add(contact)
        before = {}
    else:
        before = audit.snapshot(contact, CONTACT_FIELDS)
    for k, v in values.items():
        setattr(contact, k, v)
    contact.updated_by = actor.id
    db.session.flush()
    if contact.is_primary:
        db.session.execute(update(ClientContact)
                           .where(ClientContact.client_id == client.id, ClientContact.id != contact.id)
                           .values(is_primary=False))
    after = audit.snapshot(contact, CONTACT_FIELDS)
    old, new = (({}, after) if creating else audit.changes(before, after))
    if new:
        audit.record("add_contact" if creating else "update_contact", "client", client.id, module="clients",
                     old=old or None, new=new, actor=actor, refs={"contact_id": contact.id, "contact": contact.name})
    return contact


def remove_contact(client: Client, contact: ClientContact, actor) -> None:
    from datetime import datetime, timezone
    contact.deleted_at = datetime.now(timezone.utc)
    contact.is_primary = False
    audit.record("remove_contact", "client", client.id, module="clients", actor=actor,
                 refs={"contact_id": contact.id, "contact": contact.name})


def add_interaction(client: Client, data: dict, actor) -> ClientInteraction:
    it = ClientInteraction(client_id=client.id, created_by=actor.id, kind=data["kind"],
                           occurred_at=data["occurred_at"], summary=data["summary"].strip(),
                           contact_id=data.get("contact_id") or None, next_follow_up=data.get("next_follow_up"),
                           engagement_id=data.get("engagement_id") or None)
    db.session.add(it)
    db.session.flush()
    audit.record("log_interaction", "client", client.id, module="clients", actor=actor,
                 refs={"interaction_id": it.id, "kind": it.kind})
    return it


# ------------------------------------------------------------------ vendors

def save_vendor(vendor: Vendor | None, data: dict, actor, confirmed_not_duplicate: bool = False) -> Vendor:
    values = _clean(data, VENDOR_FIELDS)
    creating = vendor is None
    if creating or values["name"] != vendor.name or values.get("gstin") != vendor.gstin:
        _guard(find_vendor_duplicates(values, None if creating else vendor.id), confirmed_not_duplicate)
    if creating:
        vendor = Vendor(created_by=actor.id)
        db.session.add(vendor)
        before = {}
    else:
        before = audit.snapshot(vendor, VENDOR_FIELDS)
    for k, v in values.items():
        setattr(vendor, k, v)
    vendor.normalized_name = normalize_name(vendor.name)
    vendor.updated_by = actor.id
    db.session.flush()
    after = audit.snapshot(vendor, VENDOR_FIELDS)
    old, new = (({}, after) if creating else audit.changes(before, after))
    if new:
        audit.record("create" if creating else "update", "vendor", vendor.id, module="vendors",
                     old=old or None, new=new, actor=actor)
    return vendor
