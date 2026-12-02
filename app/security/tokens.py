"""Random tokens for links and sessions. Only SHA-256 hashes are stored in the database."""
from __future__ import annotations

import hashlib
import secrets


def new_token() -> tuple[str, str]:
    """Returns (raw token for the URL/cookie, hash for the database)."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_token(raw)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
