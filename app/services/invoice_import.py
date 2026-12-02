"""Import invoices issued before the portal existed.

CSV columns (header row required; extra columns ignored):
  invoice_no, invoice_date, client_name, amount            — required
  amount_received, due_date, description                    — optional

* The original number is kept; the matching number series is moved past it so new numbers never clash.
* Money already received is recorded against the invoice but NOT posted to the ledger — it was received
  before the portal, so it is already part of the bank account's opening balance.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select

from app.extensions import db
from app.models import Client, Invoice, InvoiceItem, NumberSeries, Receipt, ReceiptAllocation
from app.services import audit
from app.services.clients import normalize_name
from app.services.invoices import default_bank_id, refresh_status
from app.services.numbering import ensure_at_least, next_number
from app.utils.money import amount_in_words

DATE_FORMATS = ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%b-%Y", "%d %b %Y", "%d.%m.%Y")


@dataclass
class Row:
    line: int
    invoice_no: str
    invoice_date: date | None
    due_date: date | None
    client_name: str
    amount: Decimal | None
    received: Decimal
    description: str
    series_code: str | None = None
    serial: int | None = None
    client_id: object = None
    client_note: str = ""
    errors: list[str] = field(default_factory=list)


def _date(v: str) -> date | None:
    v = (v or "").strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(v, fmt).date()
        except ValueError:
            continue
    return None


def _money(v: str) -> Decimal | None:
    v = re.sub(r"[₹,\s]", "", v or "")
    if not v:
        return None
    try:
        return Decimal(v).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def parse(data: bytes) -> list[Row]:
    text = data.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    headers = {(h or "").strip().lower() for h in (reader.fieldnames or [])}
    missing = {"invoice_no", "invoice_date", "client_name", "amount"} - headers
    if missing:
        raise ValueError(f"The CSV is missing column(s): {', '.join(sorted(missing))}.")
    series = db.session.scalars(select(NumberSeries).where(NumberSeries.code.like("INV_%"))).all()
    existing = set(db.session.scalars(select(Invoice.invoice_no).where(Invoice.invoice_no.is_not(None))))
    clients = db.session.scalars(select(Client).where(Client.deleted_at.is_(None))).all()
    by_norm = {c.normalized_name: c for c in clients}
    seen: set[str] = set()
    rows = []
    for i, raw in enumerate(reader, start=2):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        if not any(r.values()):
            continue
        row = Row(line=i, invoice_no=r.get("invoice_no", "").upper().replace(" ", ""),
                  invoice_date=_date(r.get("invoice_date", "")), due_date=_date(r.get("due_date", "")),
                  client_name=r.get("client_name", ""), amount=_money(r.get("amount", "")),
                  received=_money(r.get("amount_received", "")) or Decimal("0"),
                  description=r.get("description", "") or "Imported invoice (issued before the portal)")
        if not row.invoice_no:
            row.errors.append("missing invoice number")
        elif row.invoice_no in existing or row.invoice_no in seen:
            row.errors.append("invoice number already exists")
        seen.add(row.invoice_no)
        match = max((s for s in series if row.invoice_no.startswith(s.prefix)), key=lambda s: len(s.prefix), default=None)
        if match is None:
            row.errors.append("number doesn't match any invoice series prefix")
        else:
            row.series_code = match.code
            tail = row.invoice_no[len(match.prefix):]
            row.serial = int(tail) if tail.isdigit() else None
        if row.invoice_date is None:
            row.errors.append("invalid date (use DD-MM-YYYY)")
        if row.amount is None or row.amount <= 0:
            row.errors.append("invalid amount")
        elif row.received < 0 or row.received > row.amount:
            row.errors.append("amount received must be between 0 and the amount")
        if not row.client_name:
            row.errors.append("missing client name")
        else:
            norm = normalize_name(row.client_name)
            if norm in by_norm:
                row.client_id, row.client_note = by_norm[norm].id, f"existing client {by_norm[norm].client_code}"
            else:
                best = db.session.execute(select(Client, func.similarity(Client.normalized_name, norm).label("s"))
                                          .where(Client.deleted_at.is_(None))
                                          .order_by(func.similarity(Client.normalized_name, norm).desc())
                                          .limit(1)).first()
                if best and best.s >= 0.6:
                    row.client_id = best.Client.id
                    row.client_note = f"matched to {best.Client.name} ({best.Client.client_code})"
                else:
                    row.client_note = "new client will be created"
        rows.append(row)
    if not rows:
        raise ValueError("The CSV has no invoice rows.")
    return rows


def run_import(rows: list[Row], actor) -> int:
    if any(r.errors for r in rows):
        raise ValueError("Fix the rows with errors first.")
    bank_id = default_bank_id()
    created_clients: dict[str, object] = {}
    highest: dict[str, int] = {}
    for r in rows:
        client_id = r.client_id
        if client_id is None:
            norm = normalize_name(r.client_name)
            if norm not in created_clients:
                c = Client(client_code=next_number("CLIENT"), name=r.client_name, normalized_name=norm,
                           org_type="other", notes="Created by invoice import — please complete the details.",
                           created_by=actor.id, updated_by=actor.id)
                db.session.add(c)
                db.session.flush()
                created_clients[norm] = c.id
            client_id = created_clients[norm]
        inv = Invoice(invoice_no=r.invoice_no, series_code=r.series_code, source="imported", layout="itemized",
                      client_id=client_id, invoice_date=r.invoice_date, due_date=r.due_date, status="issued",
                      bill_to_name=r.client_name, subtotal=r.amount, taxable_amount=r.amount, total_amount=r.amount,
                      amount_in_words=amount_in_words(r.amount), bank_account_id=bank_id,
                      issued_at=datetime.combine(r.invoice_date, datetime.min.time()), issued_by=actor.id,
                      created_by=actor.id, updated_by=actor.id, notes="Imported — issued before the portal.")
        inv.line_items.append(InvoiceItem(seq=1, description=r.description, quantity=Decimal(1), rate=r.amount,
                                          taxable_amount=r.amount, line_total=r.amount))
        db.session.add(inv)
        db.session.flush()
        if r.received > 0:
            rc = Receipt(receipt_no=next_number("RECEIPT"), client_id=client_id, received_date=r.invoice_date,
                         amount=r.received, bank_account_id=bank_id, payment_method="Imported",
                         description="Received before the portal (imported; already in the opening bank balance)",
                         idempotency_key=f"import:{r.invoice_no}", created_by=actor.id, updated_by=actor.id)
            db.session.add(rc)
            db.session.flush()
            db.session.add(ReceiptAllocation(receipt_id=rc.id, invoice_id=inv.id, amount=r.received))
            db.session.flush()
        refresh_status(inv)
        if r.serial is not None:
            highest[r.series_code] = max(highest.get(r.series_code, 0), r.serial)
    for code, serial in highest.items():
        ensure_at_least(code, serial)
    audit.record("import", "invoice", None, module="invoices", actor=actor,
                 new={"invoices": len(rows), "new_clients": len(created_clients)},
                 refs={"numbers": [r.invoice_no for r in rows][:50], "series_moved_to": highest})
    return len(rows)
