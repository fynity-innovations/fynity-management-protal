"""Business dates are Indian dates (IST), even though timestamps are stored in UTC."""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def now_ist() -> datetime:
    return datetime.now(IST)


def today_ist() -> date:
    return now_ist().date()


def months_between(start: date, end: date) -> tuple[int, int]:
    """Whole months and leftover days from start to end (end inclusive). 01-01 → 30-06 = (6, 0)."""
    from calendar import monthrange
    from datetime import timedelta
    stop = end + timedelta(days=1)
    months = (stop.year - start.year) * 12 + stop.month - start.month
    def add(m):
        y, mo = divmod(start.month - 1 + m, 12)
        y, mo = start.year + y, mo + 1
        return date(y, mo, min(start.day, monthrange(y, mo)[1]))
    if add(months) > stop:
        months -= 1
    return months, (stop - add(months)).days


def duration_label(start: date | None, end: date | None) -> str:
    """'3 days', '6 months', '7 months 10 days', '1 year 2 months' (end date inclusive)."""
    if not start or not end or end < start:
        return ""
    days = (end - start).days + 1
    months, rest = months_between(start, end)
    if months == 0:
        return f"{days} day{'s' if days != 1 else ''}"
    years, months = divmod(months, 12)
    parts = []
    if years:
        parts.append(f"{years} year{'s' if years != 1 else ''}")
    if months:
        parts.append(f"{months} month{'s' if months != 1 else ''}")
    if rest:
        parts.append(f"{rest} day{'s' if rest != 1 else ''}")
    return " ".join(parts)
