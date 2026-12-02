"""Shared handling for the full employee-details form (self-registration, admin add, admin edit)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.blueprints.employees.forms import FILE_FIELDS, NOT_STORED
from app.services.people import SENSITIVE_KEYS
from app.services.storage import DOCUMENT_TYPES, IMAGE_TYPES, save_upload

RESTRICTED = {"aadhaar_front", "aadhaar_back", "pan_card"}
ADMIN_ONLY = {"email", "employee_type", "designation", "department", "employment_type", "work_location",
              "joining_date", "expected_end_date", "create_login"}


def save_files(form, *, folder: str, actor=None) -> list[tuple[str, object]]:
    """Store every document the form carries. Returns [(category, File)]. Photos must be images."""
    out = []
    for field, category in FILE_FIELDS.items():
        up = getattr(form, field).data
        if up and getattr(up, "filename", ""):
            allowed = IMAGE_TYPES if field == "photo" else DOCUMENT_TYPES
            sens = "restricted" if field in RESTRICTED else "confidential"
            out.append((category, save_upload(up, allowed=allowed, max_bytes=5 * 1024 * 1024, folder=folder,
                                               sensitivity=sens, actor=actor)))
    return out


def chosen_files(form) -> set[str]:
    return {f for f in FILE_FIELDS if getattr(getattr(form, f).data, "filename", "")}


def split(form) -> tuple[dict, dict]:
    """(plain data, sensitive data). Dates / decimals stay typed; the caller serialises if needed."""
    form.apply_same_address()
    data = {k: v for k, v in form.data.items() if k not in NOT_STORED}
    sensitive = {k: data.pop(k, None) or "" for k in SENSITIVE_KEYS}
    return data, sensitive


def jsonable(d: dict) -> dict:
    return {k: (v.isoformat() if isinstance(v, date) else (str(v) if isinstance(v, Decimal) else v)) for k, v in d.items()}
