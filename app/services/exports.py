"""Full-detail downloads (Excel / CSV) for list pages — every field, following the filters on screen.

Usage in a view:
    if (fmt := exports.wanted()):
        return exports.respond("payslips", COLUMNS, rows, fmt, actor=current_user)
COLUMNS: list of (header, kind) where kind is "text" | "money" | "date" | "datetime" | "number".
Every download is written to the activity log (who downloaded what, how many rows).
"""
from __future__ import annotations

import csv
import io
from datetime import date, datetime
from decimal import Decimal

from flask import Response, request

from app.utils.dates import IST, today_ist

FORMATS = ("xlsx", "csv")


def wanted() -> str | None:
    fmt = request.args.get("export")
    return fmt if fmt in FORMATS else None


def _cell(v, kind: str):
    if v is None:
        return None
    if kind == "money":
        return float(v) if isinstance(v, (Decimal, int, float)) else v
    if kind == "datetime" and isinstance(v, datetime):
        return v.astimezone(IST).replace(tzinfo=None)
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v)
    if isinstance(v, dict):
        return v.get("name") or ", ".join(f"{k}: {x}" for k, x in v.items())
    return v


def _csv_value(v, kind: str):
    v = _cell(v, kind)
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%d-%m-%Y %H:%M")
    if isinstance(v, date):
        return v.strftime("%d-%m-%Y")
    if kind == "money" and isinstance(v, float):
        return f"{v:.2f}"
    return v


def to_xlsx(title: str, columns: list[tuple[str, str]], rows: list[list]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31].replace("/", "-")
    ws.append([h for h, _ in columns])
    head = PatternFill("solid", fgColor="1D1D3F")
    for c in ws[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFF"), head
        c.alignment = Alignment(vertical="center", wrap_text=True)
    for r in rows:
        ws.append([_cell(v, k) for v, (_, k) in zip(r, columns)])
    fmt = {"money": "#,##,##0.00", "date": "dd-mm-yyyy", "datetime": "dd-mm-yyyy hh:mm", "number": "0.##"}
    for i, (h, kind) in enumerate(columns, 1):
        letter = get_column_letter(i)
        if kind in fmt:
            for (cell,) in ws.iter_rows(min_row=2, min_col=i, max_col=i):
                cell.number_format = fmt[kind]
        width = max([len(h)] + [len(str(_csv_value(r[i - 1], kind))) for r in rows[:500] if i - 1 < len(r)])
        ws.column_dimensions[letter].width = min(max(width + 2, 10), 50)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def to_csv(columns: list[tuple[str, str]], rows: list[list]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([h for h, _ in columns])
    for r in rows:
        w.writerow([_csv_value(v, k) for v, (_, k) in zip(r, columns)])
    return "﻿" + buf.getvalue()            # BOM so Excel opens ₹ and Telugu names correctly


def respond(name: str, columns: list[tuple[str, str]], rows: list[list], fmt: str, *, actor=None,
            module: str = "exports") -> Response:
    from app.extensions import db
    from app.services import audit
    stamp = today_ist().strftime("%Y-%m-%d")
    filename = f"{name}-{stamp}.{fmt}"
    audit.record("export", name, None, module=module, actor=actor,
                 new={"format": fmt, "rows": len(rows), "filters": {k: v for k, v in request.args.items()
                                                                    if k != "export" and v}})
    db.session.commit()
    if fmt == "xlsx":
        resp = Response(to_xlsx(name, columns, rows),
                        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    else:
        resp = Response(to_csv(columns, rows), mimetype="text/csv; charset=utf-8")
    resp.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    resp.headers["Cache-Control"] = "private, no-store"
    return resp
