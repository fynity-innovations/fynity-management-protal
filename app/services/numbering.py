"""Document numbers: FYN + type + 251128 + running serial (see number_series table).

Allocation is a single atomic UPSERT, so two admins issuing at the same moment always get different numbers.
Call inside the same DB transaction that saves the document — if that transaction rolls back, the number
is released too (no gaps).
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import text

from app.extensions import db
from app.models import NumberSeries

_NEXT = text("""
    INSERT INTO document_sequences (series_code, period_key, last_value)
    VALUES (:code, :period, 1)
    ON CONFLICT (series_code, period_key)
    DO UPDATE SET last_value = document_sequences.last_value + 1
    RETURNING last_value
""")

_ENSURE_AT_LEAST = text("""
    INSERT INTO document_sequences (series_code, period_key, last_value)
    VALUES (:code, :period, :value)
    ON CONFLICT (series_code, period_key)
    DO UPDATE SET last_value = GREATEST(document_sequences.last_value, EXCLUDED.last_value)
""")


class NumberingError(RuntimeError):
    pass


def _series(code: str) -> NumberSeries:
    series = db.session.get(NumberSeries, code)
    if series is None or not series.is_active:
        raise NumberingError(f"Number series {code!r} is missing or inactive")
    return series


def format_number(series: NumberSeries, value: int, on_date: date | None = None) -> str:
    period = (on_date or date.today()).strftime(series.period_format) if series.period_format else ""
    return f"{series.prefix}{period}{value:0{series.seq_width}d}"


def next_number(code: str, on_date: date | None = None) -> str:
    """Allocate and return the next number, e.g. next_number('INV_WORKSHOP') -> 'FYNWS251128003'."""
    series = _series(code)
    period = (on_date or date.today()).strftime(series.period_format) if series.period_format else ""
    value = db.session.execute(_NEXT, {"code": code, "period": period}).scalar_one()
    return format_number(series, value, on_date)


def ensure_at_least(code: str, value: int, period: str = "") -> None:
    """Move a counter forward (never back) — used after importing legacy documents."""
    _series(code)
    db.session.execute(_ENSURE_AT_LEAST, {"code": code, "period": period, "value": value})


def parse_serial(code: str, number: str) -> int:
    """'FYNWS251128002' -> 2 for series INV_WORKSHOP (running-counter series only)."""
    series = _series(code)
    if series.period_format or not number.startswith(series.prefix):
        raise NumberingError(f"{number!r} does not belong to series {code}")
    return int(number[len(series.prefix):])
