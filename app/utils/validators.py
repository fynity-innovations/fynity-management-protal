"""Field rules used on every people-facing form.

* Phone: Indian mobile, +91 prefix optional, exactly 10 digits starting 6–9.
* Email: only the domains in ALLOWED_EMAIL_DOMAINS (default gmail.com; empty = any domain).
* Names: letters, spaces and dots only (initials like "K. Ravi").
"""
from __future__ import annotations

import re

from flask import current_app
from wtforms.validators import ValidationError

PHONE_RE = re.compile(r"^[6-9]\d{9}$")
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z .]*$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


def normalize_phone(value: str | None) -> str:
    v = re.sub(r"[\s\-()]", "", value or "")
    if v.startswith("+91"):
        v = v[3:]
    elif v.startswith("91") and len(v) == 12:
        v = v[2:]
    elif v.startswith("0") and len(v) == 11:
        v = v[1:]
    return v


def phone_error(value: str | None) -> str | None:
    v = normalize_phone(value)
    if v and not PHONE_RE.match(v):
        return "Enter a valid 10-digit Indian mobile number."
    return None


def allowed_domains() -> list[str]:
    raw = current_app.config.get("ALLOWED_EMAIL_DOMAINS", "gmail.com") if current_app else "gmail.com"
    return [d.strip().lower() for d in (raw or "").split(",") if d.strip()]


def email_error(value: str | None) -> str | None:
    v = (value or "").strip().lower()
    if not v:
        return None
    if not EMAIL_RE.match(v):
        return "Enter a valid email address."
    doms = allowed_domains()
    if doms and v.rsplit("@", 1)[-1] not in doms:
        return "Use a " + " / ".join("@" + d for d in doms) + " address."
    return None


def name_error(value: str | None) -> str | None:
    v = (value or "").strip()
    if v and not NAME_RE.match(v):
        return "Use letters only (spaces and dots are fine)."
    return None


# ---- WTForms validators

def indian_mobile(form, field):
    v = normalize_phone(field.data)
    if v and not PHONE_RE.match(v):
        raise ValidationError("Enter a valid 10-digit Indian mobile number.")
    field.data = v


def allowed_email(form, field):
    err = email_error(field.data)
    if err:
        raise ValidationError(err)
    field.data = (field.data or "").strip().lower()


def letters_only(form, field):
    err = name_error(field.data)
    if err:
        raise ValidationError(err)
    field.data = re.sub(r"\s+", " ", (field.data or "").strip())
