"""Invoices (PRD §8.2).

Lifecycle: draft (editable, no number) → issued (number assigned, bill-to frozen, PDF stored)
           → partially_paid / paid (from receipts) | cancelled (reason required, number never reused)

Layouts match Fynity's existing documents (app/templates/pdf/invoice.html):
  workshop   — sections table + "students × fee per student"
  instalment — total cost → this instalment (phase) → amount payable
  itemized   — ordinary line items
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select

from app.extensions import db
from app.models import (BankAccount, Client, ClientContact, CompanySettings, Engagement, Invoice, InvoiceItem,
                        PaymentPhase, Receipt, ReceiptAllocation, TaxRate, WorkshopDetails, WorkshopSection)
from app.services import audit
from app.services.engagements import section_totals, sections
from app.services.numbering import next_number
from app.utils.dates import today_ist
from app.utils.money import amount_in_words

SERIES_FOR_TYPE = {"workshop": "INV_WORKSHOP", "program": "INV_PROGRAM", "project": "INV_PROJECT",
                   "event": "INV_EVENT", None: "INV_OTHER"}
TYPE_FOR_SERIES = {v: k for k, v in SERIES_FOR_TYPE.items()}
LABEL_FOR_TYPE = {"workshop": "Workshop", "program": "Program", "project": "Project", "event": "Event"}
BILL_TO_FIELDS = ["bill_to_attention", "bill_to_name", "bill_to_contact", "bill_to_address", "bill_to_gstin",
                  "bill_to_state_code", "bill_to_email", "bill_to_phone"]
HEADER_FIELDS = ["invoice_date", "due_date", "reference_no", "notes", "terms", "bank_account_id",
                 "place_of_supply"] + BILL_TO_FIELDS
TWO = Decimal("0.01")


class InvoiceError(ValueError):
    pass


def _d(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(TWO, rounding=ROUND_HALF_UP)


def company() -> CompanySettings:
    return db.session.get(CompanySettings, 1)


def default_bank_id():
    return db.session.scalar(select(BankAccount.id).where(BankAccount.show_on_invoice.is_(True),
                                                          BankAccount.is_active.is_(True)))


# ------------------------------------------------------------------ prefill

def bill_to_from_client(client: Client | None, contact: ClientContact | None = None) -> dict:
    if client is None:
        return {}
    addr = [client.address_line1, client.address_line2,
            ", ".join(p for p in [client.city, f"{client.state or ''} {('- ' + client.pincode) if client.pincode else ''}".strip()] if p)]
    return {
        "bill_to_attention": "Accounts Department" if client.org_type in ("college", "university", "company") else None,
        "bill_to_name": client.name,
        "bill_to_contact": f"{contact.name}{', ' + contact.designation if contact and contact.designation else ''}" if contact else None,
        "bill_to_address": "\n".join(a for a in addr if a and a.strip()) or None,
        "bill_to_gstin": client.gstin, "bill_to_state_code": client.state_code,
        "bill_to_email": (contact.email if contact and contact.email else client.email),
        "bill_to_phone": (contact.phone if contact and contact.phone else client.phone),
        "place_of_supply": client.state_code,
    }


def workshop_details(eng: Engagement, fee_override: Decimal | None = None,
                     section: WorkshopSection | None = None) -> tuple[dict, list[dict]]:
    """Overall workshop invoice (all sections), or a section-wise invoice when `section` is given."""
    from app.utils.dates import duration_label
    wd = db.session.get(WorkshopDetails, eng.id)
    ws_fee = wd.per_student_cost if wd and wd.per_student_cost else None
    secs = [section] if section is not None else sections(eng.id)
    # sections with nobody in them and no budget are placeholders — they don't go on the invoice
    secs = [s for s in secs if (s.student_count or 0) > 0 or (s.budget or 0) > 0]
    rows, lines = [], []
    for s in secs:
        fee = fee_override if fee_override is not None else (s.per_student_cost or ws_fee)
        n = s.student_count or 0
        amount = _d(fee * n) if fee and n else _d(s.budget)
        start, end = s.start_date or eng.start_date, s.end_date or eng.end_date
        sub = " · ".join(p for p in [s.branch, s.academic_year] if p)
        when = (f"{start:%d %b %Y}" + (f" to {end:%d %b %Y}" if end and end != start else "")) if start else ""
        rows.append({"name": s.title, "branch": s.branch, "year": s.academic_year, "students": n,
                     "fee": str(fee) if fee and n else None, "amount": str(amount),
                     "start_date": start.isoformat() if start else None, "end_date": end.isoformat() if end else None,
                     "duration": duration_label(start, end) if start and end else ""})
        desc = f"{s.title}" + (f" ({sub})" if sub else "") + (f" — {when}" if when else "")
        if fee and n:
            lines.append({"description": desc, "quantity": Decimal(n), "rate": _d(fee), "hsn_sac": None})
        else:
            lines.append({"description": desc, "quantity": Decimal(1), "rate": amount, "hsn_sac": None})
    if not lines:                                   # no sections: one line for the whole workshop
        fee = fee_override if fee_override is not None else ws_fee
        n = eng.participant_count or 0
        if fee and n:
            lines.append({"description": f"Workshop fee — {eng.title}", "quantity": Decimal(n), "rate": _d(fee),
                          "hsn_sac": None})
        else:
            lines.append({"description": f"Workshop fee — {eng.title}", "quantity": Decimal(1),
                          "rate": _d(eng.contract_value), "hsn_sac": None})
    students = sum(r["students"] for r in rows) or (eng.participant_count or 0)
    fees = {r["fee"] for r in rows if r["fee"]}
    if section is not None:
        start, end = section.start_date or eng.start_date, section.end_date or eng.end_date
        title = f"{eng.title} — {section.title}"
    else:
        start, end, title = eng.start_date, eng.end_date, eng.title
    one_fee = fees.pop() if len(fees) == 1 else None
    details = {"title": title, "workshop_title": eng.title, "code": eng.code,
               "start_date": start.isoformat() if start else None, "end_date": end.isoformat() if end else None,
               "duration": duration_label(start, end) if start and end else "",
               "location": eng.location, "mode": eng.delivery_mode,
               "sections": rows, "total_students": students,
               "fee_per_student": one_fee or (str(fee_override) if fee_override is not None else
                                              (str(ws_fee) if ws_fee else None)),
               "scope": "section" if section is not None else "overall",
               "section_name": section.title if section is not None else None}
    return details, lines


def instalment_details(eng: Engagement, phase: PaymentPhase, domain: str | None = None,
                       label: str | None = None) -> tuple[dict, list[dict]]:
    pct = None
    if eng.contract_value:
        raw = phase.expected_amount / eng.contract_value * 100
        pct = str(raw.quantize(Decimal("1"))) if raw == raw.quantize(Decimal("1")) else str(raw.quantize(TWO))
    earlier = db.session.execute(
        select(PaymentPhase.name, Invoice.total_amount).join(Invoice, Invoice.payment_phase_id == PaymentPhase.id)
        .where(PaymentPhase.engagement_id == eng.id, PaymentPhase.seq < phase.seq,
               Invoice.status.notin_(("draft", "cancelled"))).order_by(PaymentPhase.seq)).all()
    details = {"engagement_label": LABEL_FOR_TYPE[eng.type], "engagement_title": eng.title,
               "domain": domain if domain is not None else eng.category, "total_cost": str(eng.contract_value),
               "instalment_label": label or phase.name, "instalment_pct": pct,
               "previously_invoiced": [{"label": n, "amount": str(a)} for n, a in earlier]}
    return details, [{"description": f"{label or phase.name} — {eng.title}", "quantity": Decimal(1),
                      "rate": _d(phase.expected_amount), "hsn_sac": None}]


# ------------------------------------------------------------------ totals & GST

def compute_totals(inv: Invoice, lines: list[dict], tax_rate: Decimal, discount: Decimal) -> list[InvoiceItem]:
    co = company()
    if tax_rate > 0 and not co.gstin:
        raise InvoiceError("The company has no GSTIN in Settings, so GST can't be charged. "
                           "Choose “Exempt / Not registered” or add the GSTIN first.")
    items, subtotal = [], Decimal("0")
    for i, ln in enumerate(lines, 1):
        qty = Decimal(str(ln["quantity"] or 1))
        rate = _d(ln["rate"])
        if qty <= 0 or rate < 0:
            raise InvoiceError(f"Line {i}: quantity must be positive and rate can't be negative.")
        amount = _d(qty * rate)
        subtotal += amount
        items.append(InvoiceItem(seq=i, description=ln["description"].strip(), hsn_sac=ln.get("hsn_sac") or None,
                                 quantity=qty, rate=rate, discount=Decimal("0"), taxable_amount=amount,
                                 tax_rate=tax_rate, tax_amount=Decimal("0"), line_total=amount))
    if not items:
        raise InvoiceError("Add at least one line.")
    discount = _d(discount)
    if discount < 0 or discount > subtotal:
        raise InvoiceError("Discount must be between 0 and the subtotal.")
    taxable = subtotal - discount
    tax = _d(taxable * tax_rate / 100)
    intra = bool(co.state_code) and (inv.place_of_supply or co.state_code) == co.state_code
    cgst = sgst = igst = Decimal("0")
    if tax:
        if intra:
            cgst = _d(tax / 2)
            sgst = tax - cgst
        else:
            igst = tax
    # spread tax onto lines for the record (proportional)
    for it in items:
        share = (it.taxable_amount / subtotal) if subtotal else Decimal("0")
        it.taxable_amount = _d(it.taxable_amount - discount * share)
        it.tax_amount = _d(it.taxable_amount * tax_rate / 100)
        it.line_total = it.taxable_amount + it.tax_amount
    gross = taxable + cgst + sgst + igst
    round_off = gross.quantize(Decimal("1"), rounding=ROUND_HALF_UP) - gross
    inv.subtotal, inv.discount_amount, inv.taxable_amount = subtotal, discount, taxable
    inv.cgst_amount, inv.sgst_amount, inv.igst_amount, inv.round_off = cgst, sgst, igst, round_off
    inv.total_amount = gross + round_off
    inv.amount_in_words = amount_in_words(inv.total_amount)
    return items


# ------------------------------------------------------------------ drafts

@dataclass
class DraftInput:
    header: dict
    layout: str
    lines: list[dict]
    tax_rate_id: uuid.UUID | None = None
    discount: Decimal = Decimal("0")
    details: dict | None = None


def _phase_already_invoiced(phase_id, exclude_id=None) -> str | None:
    stmt = select(Invoice).where(Invoice.payment_phase_id == phase_id, Invoice.status != "cancelled")
    if exclude_id:
        stmt = stmt.where(Invoice.id != exclude_id)
    inv = db.session.scalars(stmt.limit(1)).first()
    return (inv.invoice_no or "a draft invoice") if inv else None


def _section_already_invoiced(section_id, exclude_id=None) -> str | None:
    stmt = select(Invoice).where(Invoice.section_id == section_id, Invoice.status != "cancelled")
    if exclude_id:
        stmt = stmt.where(Invoice.id != exclude_id)
    inv = db.session.scalars(stmt.limit(1)).first()
    return (inv.invoice_no or "a draft invoice") if inv else None


def save_draft(inv: Invoice | None, *, engagement: Engagement | None, phase: PaymentPhase | None, client_id,
               data: DraftInput, actor, section: WorkshopSection | None = None) -> Invoice:
    if inv is not None and inv.status != "draft":
        raise InvoiceError("Issued invoices can't be edited. Cancel it and create a new one if something is wrong.")
    if section is not None:
        if engagement is None or section.engagement_id != engagement.id or section.deleted_at is not None:
            raise InvoiceError("That section doesn't belong to this workshop.")
        dup = _section_already_invoiced(section.id, inv.id if inv else None)
        if dup:
            raise InvoiceError(f"Section “{section.title}” is already invoiced on {dup}.")
    if phase is not None:
        dup = _phase_already_invoiced(phase.id, inv.id if inv else None)
        if dup:
            raise InvoiceError(f"This payment phase is already invoiced on {dup}.")
    client = db.session.get(Client, client_id) if client_id else None
    if client is None:
        raise InvoiceError("Choose the client being billed.")
    h = data.header
    if not (h.get("bill_to_name") or "").strip():
        raise InvoiceError("Enter who the invoice is billed to.")
    if h.get("due_date") and h.get("invoice_date") and h["due_date"] < h["invoice_date"]:
        raise InvoiceError("The due date is before the invoice date.")

    creating = inv is None
    if creating:
        inv = Invoice(series_code=SERIES_FOR_TYPE[engagement.type if engagement else None], created_by=actor.id)
        db.session.add(inv)
    before = {} if creating else audit.snapshot(inv, HEADER_FIELDS + ["layout", "total_amount"])
    inv.engagement_id = engagement.id if engagement else None
    inv.payment_phase_id = phase.id if phase else None
    inv.section_id = section.id if section is not None else None
    inv.client_id = client.id
    inv.layout = data.layout
    for k in HEADER_FIELDS:
        if k in h:
            v = h[k]
            setattr(inv, k, (v.strip() or None) if isinstance(v, str) else v)
    if not inv.bank_account_id:
        inv.bank_account_id = default_bank_id()
    inv.details = data.details or {}
    tax = db.session.get(TaxRate, data.tax_rate_id) if data.tax_rate_id else None
    items = compute_totals(inv, data.lines, tax.rate if tax else Decimal("0"), data.discount)
    inv.line_items.clear()
    db.session.flush()
    inv.line_items.extend(items)
    inv.updated_by = actor.id
    db.session.flush()
    after = audit.snapshot(inv, HEADER_FIELDS + ["layout", "total_amount"])
    old, new = ({}, after) if creating else audit.changes(before, after)
    if new:
        audit.record("create_draft" if creating else "update_draft", "invoice", inv.id, module="invoices",
                     old=old or None, new=new, actor=actor)
    return inv


def delete_draft(inv: Invoice, actor) -> None:
    if inv.status != "draft":
        raise InvoiceError("Only drafts can be deleted. Issued invoices are cancelled instead.")
    audit.record("delete_draft", "invoice", inv.id, module="invoices", actor=actor,
                 old={"bill_to_name": inv.bill_to_name, "total_amount": inv.total_amount})
    db.session.delete(inv)


# ------------------------------------------------------------------ issue / cancel / status

def issue(inv: Invoice, actor) -> Invoice:
    from app.services.invoice_pdf import render_and_store
    locked = db.session.scalar(select(Invoice).where(Invoice.id == inv.id).with_for_update())
    if locked.status != "draft":
        raise InvoiceError(f"Already issued as {locked.invoice_no}.")
    if locked.total_amount <= 0:
        raise InvoiceError("The invoice total must be greater than zero.")
    if locked.invoice_date > today_ist():
        raise InvoiceError("The invoice date can't be in the future.")
    if locked.payment_phase_id and _phase_already_invoiced(locked.payment_phase_id, locked.id):
        raise InvoiceError("This payment phase was invoiced in the meantime.")
    locked.invoice_no = next_number(locked.series_code)
    locked.status = "issued"
    locked.issued_at = datetime.now(timezone.utc)
    locked.issued_by = actor.id
    db.session.flush()
    refresh_status(locked)
    render_and_store(locked, actor)
    audit.record("issue", "invoice", locked.id, module="invoices", actor=actor,
                 new={"invoice_no": locked.invoice_no, "total_amount": locked.total_amount})
    return locked


def received_on(inv_id) -> Decimal:
    return db.session.scalar(select(func.coalesce(func.sum(ReceiptAllocation.amount), 0))
                             .join(Receipt, Receipt.id == ReceiptAllocation.receipt_id)
                             .where(ReceiptAllocation.invoice_id == inv_id, Receipt.status == "active")) or Decimal("0")


def refresh_status(inv: Invoice) -> None:
    if inv.status in ("draft", "cancelled"):
        return
    got = received_on(inv.id)
    inv.status = "paid" if got >= inv.total_amount else ("partially_paid" if got > 0 else "issued")


def cancel(inv: Invoice, reason: str, actor) -> None:
    if not reason or not reason.strip():
        raise InvoiceError("A reason is required to cancel an invoice.")
    if inv.status in ("draft", "cancelled"):
        raise InvoiceError("Only issued invoices can be cancelled.")
    if received_on(inv.id) > 0:
        raise InvoiceError("Payments are recorded against this invoice. Reverse them first, then cancel.")
    old = inv.status
    inv.status = "cancelled"
    inv.cancelled_at = datetime.now(timezone.utc)
    inv.cancelled_by = actor.id
    inv.cancel_reason = reason.strip()
    audit.record("cancel", "invoice", inv.id, module="invoices", actor=actor, reason=reason.strip(),
                 old={"status": old}, new={"status": "cancelled"}, refs={"invoice_no": inv.invoice_no})


def open_invoice_for_phase(phase_id) -> Invoice | None:
    return db.session.scalars(select(Invoice).where(Invoice.payment_phase_id == phase_id,
                                                    Invoice.status.in_(("issued", "partially_paid")))).first()


def due_date_default(invoice_date: date | None) -> date:
    from datetime import timedelta
    return (invoice_date or today_ist()) + timedelta(days=15)
