"""Safe parsing of query-string filters (a bad value is ignored instead of causing a server error)."""
from __future__ import annotations

import uuid
from datetime import date


def as_uuid(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def as_date(value) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def absolute_url(endpoint: str, **values) -> str:
    """Public link for emails / sharing: built on APP_BASE_URL (the portal's real address), not the request host."""
    from flask import current_app, url_for
    base = (current_app.config.get("APP_BASE_URL") or "").rstrip("/")
    return base + url_for(endpoint, **values) if base else url_for(endpoint, _external=True, **values)
