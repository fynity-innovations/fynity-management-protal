"""Invoice PDF: build the template context from the database and render with WeasyPrint.

Issued invoices are rendered once and stored (files table, private storage); drafts render on the fly with a
DRAFT watermark. The template is app/templates/pdf/invoice.html (matches Fynity's existing invoices).
"""
from __future__ import annotations

import base64
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from flask import render_template

from app.extensions import db
from app.models import BankAccount, File, Invoice
from app.security.crypto import decrypt
from app.services.storage import read_bytes


def _data_uri(file_id) -> str | None:
    if not file_id:
        return None
    f = db.session.get(File, file_id)
    if f is None:
        return None
    return f"data:{f.mime_type};base64,{base64.b64encode(read_bytes(f)).decode()}"


def _date(v):
    if isinstance(v, date) or v is None:
        return v
    try:
        return date.fromisoformat(v)
    except (TypeError, ValueError):
        return None


def company_context() -> dict:
    from app.services.invoices import company
    c = company()
    line1 = ", ".join(p for p in [c.address_line1, c.address_line2] if p)
    line2 = ", ".join(p for p in [c.pincode, c.city, c.state, "India"] if p)
    return {
        "legal_name": c.legal_name, "display_name": c.display_name,
        "address_lines": [f"{line1} -" if line1 and line2 else line1, line2],
        "emails": [e for e in [c.email, c.secondary_email] if e] or [""],
        "phone": c.phone or "", "website": c.website or "", "pan": c.pan or "", "gstin": c.gstin,
        "signatory_name": c.signatory_name or "", "signatory_designation": c.signatory_designation or "",
        "logo_url": _data_uri(c.logo_file_id), "signature_url": _data_uri(c.signature_file_id),
        "brand_logo_url": static_data_uri("img/fynity-logo.png"),
    }


def static_data_uri(rel: str) -> str | None:
    from pathlib import Path
    from flask import current_app
    path = Path(current_app.static_folder) / rel
    return f"data:image/png;base64,{base64.b64encode(path.read_bytes()).decode()}" if path.exists() else None


def bank_context(bank_id) -> dict:
    from app.services.invoices import company
    b = db.session.get(BankAccount, bank_id) if bank_id else None
    if b is None:
        return {"account_name": "", "bank_name": "", "account_no": "", "ifsc": "", "branch": "", "upi_id": None}
    return {"account_name": company().legal_name, "bank_name": b.bank_name or b.name,
            "account_no": decrypt(b.account_no_enc) or "", "ifsc": b.ifsc or "", "branch": b.branch or "",
            "upi_id": b.upi_id}


def invoice_context(inv: Invoice) -> SimpleNamespace:
    details = dict(inv.details or {})
    for k in ("start_date", "end_date"):
        details[k] = _date(details.get(k))
    for k in ("fee_per_student", "total_cost"):
        if details.get(k) not in (None, ""):
            details[k] = Decimal(str(details[k]))
    details["previously_invoiced"] = [{"label": p["label"], "amount": Decimal(str(p["amount"]))}
                                      for p in details.get("previously_invoiced") or []]
    for r in details.get("sections") or []:
        if isinstance(r, dict):
            for k in ("start_date", "end_date"):
                r[k] = _date(r.get(k))
    from app.utils.india import STATE_CHOICES
    states = dict(STATE_CHOICES)
    half = (inv.line_items[0].tax_rate / 2) if inv.line_items else Decimal("0")
    full = inv.line_items[0].tax_rate if inv.line_items else Decimal("0")
    return SimpleNamespace(
        invoice_no=inv.invoice_no, status=inv.status, layout=inv.layout, invoice_date=inv.invoice_date,
        due_date=inv.due_date, reference_no=inv.reference_no, notes=inv.notes, terms=inv.terms,
        bill_to=SimpleNamespace(attention=inv.bill_to_attention, name=inv.bill_to_name, contact=inv.bill_to_contact,
                                address_lines=[l for l in (inv.bill_to_address or "").splitlines() if l.strip()],
                                email=inv.bill_to_email, phone=inv.bill_to_phone, gstin=inv.bill_to_gstin),
        details=SimpleNamespace(**details) if details else SimpleNamespace(),
        line_items=inv.line_items, show_hsn=any(i.hsn_sac for i in inv.line_items),
        subtotal=inv.subtotal, discount_amount=inv.discount_amount, taxable_amount=inv.taxable_amount,
        cgst_amount=inv.cgst_amount, sgst_amount=inv.sgst_amount, igst_amount=inv.igst_amount,
        cgst_rate=half, sgst_rate=half, igst_rate=full, round_off=inv.round_off, total_amount=inv.total_amount,
        tax_rate=full, is_gst=bool(inv.cgst_amount or inv.sgst_amount or inv.igst_amount),
        tax_total=inv.cgst_amount + inv.sgst_amount + inv.igst_amount, amount_in_words=inv.amount_in_words,
        place_of_supply=(f"{states.get(inv.place_of_supply, '')} ({inv.place_of_supply})".strip()
                         if inv.place_of_supply else None),
        bill_to_state=states.get(inv.bill_to_state_code) if inv.bill_to_state_code else None,
    )


def render_html(inv: Invoice) -> str:
    return render_template("pdf/invoice.html", company=company_context(), bank=bank_context(inv.bank_account_id),
                           invoice=invoice_context(inv))


def render_pdf(inv: Invoice) -> bytes:
    from weasyprint import HTML
    return HTML(string=render_html(inv)).write_pdf()


def render_and_store(inv: Invoice, actor) -> File:
    """Called once when the invoice is issued. The stored PDF is the official copy."""
    import hashlib
    import uuid
    from datetime import datetime, timezone

    from app.services.storage import backend

    data = render_pdf(inv)
    key = f"invoices/{datetime.now(timezone.utc):%Y/%m}/{inv.invoice_no}-{uuid.uuid4().hex[:8]}.pdf"
    backend().put(key, data, "application/pdf")
    f = File(storage_key=key, original_name=f"{inv.invoice_no}.pdf", mime_type="application/pdf",
             size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), sensitivity="confidential",
             uploaded_by=actor.id)
    db.session.add(f)
    db.session.flush()
    inv.pdf_file_id = f.id
    return f
