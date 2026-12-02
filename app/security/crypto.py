"""Field-level encryption for Aadhaar, PAN and bank account numbers (PRD §24.2).

FERNET_KEYS is a comma-separated list: the first key encrypts, all keys decrypt, so keys can be rotated
by prepending a new one and re-encrypting at leisure.
"""
from __future__ import annotations

from cryptography.fernet import Fernet, MultiFernet
from flask import current_app


class CryptoNotConfigured(RuntimeError):
    pass


def _fernet() -> MultiFernet:
    raw = current_app.config.get("FERNET_KEYS", "")
    keys = [k.strip() for k in raw.split(",") if k.strip()]
    if not keys:
        raise CryptoNotConfigured("FERNET_KEYS is not set (see .env.example)")
    return MultiFernet([Fernet(k) for k in keys])


def encrypt(value: str | None) -> bytes | None:
    if value is None or value == "":
        return None
    return _fernet().encrypt(value.encode("utf-8"))


def decrypt(token: bytes | None) -> str | None:
    if token is None:
        return None
    return _fernet().decrypt(bytes(token)).decode("utf-8")


def last4(value: str | None) -> str | None:
    digits = "".join(ch for ch in (value or "") if ch.isalnum())
    return digits[-4:] if digits else None


def mask_account(value_or_last4: str | None) -> str:
    """'50200117555070' or '5070' -> 'XXXXXX5070'."""
    tail = last4(value_or_last4)
    return f"XXXXXX{tail}" if tail else ""


def mask_pan(pan: str | None) -> str | None:
    """'AAKFF9544Q' -> 'AAKXX9544Q' style: hide characters 4-5."""
    if not pan or len(pan) != 10:
        return None
    return pan[:3] + "XX" + pan[5:]


def mask_aadhaar(value_or_last4: str | None) -> str:
    tail = last4(value_or_last4)
    return f"XXXX XXXX {tail}" if tail else ""
