"""Workshop structure (contract follows sections, no phantom section row, client summary) and the invoice layout
(one line per section, no SAC column, GST % at the right end)."""
from __future__ import annotations

import io

from sqlalchemy import select

from app.extensions import db
from tests.test_step4_engagements import make_engagement
from tests.test_step9_changes import admin  # noqa: F401  (fixture)


def _section(admin, eng, title, n, fee="250", **over):
    data = {"title": title, "description": "", "branch": "", "academic_year": "", "student_count": n,
            "trainer_id": "", "start_date": "", "end_date": "", "budget": "", "per_student_cost": fee,
            "delivery_mode": "", "status": "upcoming", "skills": "", **over}
    assert admin.post(f"/workshops/{eng.id}/sections/new", data=data).status_code == 302


def _contract(app, eng_id):
    from app.models import Engagement
    with app.app_context():
        return db.session.get(Engagement, eng_id).contract_value


def test_contract_follows_sections_and_overview_has_no_extra_row(app, admin):
    eng = make_engagement(app, admin, "workshop", contract="0")
    _section(admin, eng, "CSE A", "40", branch="CSE", academic_year="III Year")
    _section(admin, eng, "ECE B", "20")
    assert _contract(app, eng.id) == 15000                       # 40×250 + 20×250
    _section(admin, eng, "Empty placeholder", "0")
    assert _contract(app, eng.id) == 15000
    page = admin.get(f"/workshops/{eng.id}").data.decode()
    assert "not linked to a section" not in page and "isn't split into" not in page
    assert "Client ·" in page and "Total business" in page and "Outstanding" in page

    # a contract that was set by hand (bigger than the sections) is left alone and explained, not shown as a row
    eng2 = make_engagement(app, admin, "workshop", contract="100000")
    _section(admin, eng2, "Only section", "10", fee="300")
    assert _contract(app, eng2.id) == 100000
    page = admin.get(f"/workshops/{eng2.id}").data.decode()
    assert "isn't split into sections" in page and "not linked to a section" not in page
    assert "Use sections total" in page


def test_workshop_invoice_lists_each_section_without_sac(app, admin):
    from pypdf import PdfReader
    from app.models import BankAccount, Invoice, TaxRate
    eng = make_engagement(app, admin, "workshop", contract="0")
    _section(admin, eng, "CSE A", "40", branch="CSE", academic_year="III Year")
    _section(admin, eng, "ECE B", "20", fee="300")
    _section(admin, eng, "Placeholder", "0")
    with app.app_context():
        tax = str(db.session.scalars(select(TaxRate).where(TaxRate.is_exempt.is_(True))).first().id)
        bank = str(db.session.scalars(select(BankAccount)).first().id)
    form = admin.get(f"/invoices/new?engagement_id={eng.id}").data.decode()
    assert ">SAC<" not in form
    data = {"layout": "workshop", "invoice_date": "2026-11-20", "due_date": "2026-12-05", "fee_per_student": "",
            "client_id": str(eng.client_id), "bill_to_name": "Test College", "bill_to_attention": "",
            "bill_to_contact": "", "bill_to_address": "Somewhere", "bill_to_email": "", "bill_to_phone": "",
            "bill_to_gstin": "", "bill_to_state_code": "37", "place_of_supply": "37", "reference_no": "", "notes": "",
            "terms": "", "tax_rate_id": tax, "discount": "0", "bank_account_id": bank, "domain": "",
            "instalment_label": ""}
    assert admin.post(f"/invoices/new?engagement_id={eng.id}", data=data).status_code == 302
    with app.app_context():
        inv = db.session.scalars(select(Invoice).where(Invoice.engagement_id == eng.id)).one()
        assert [(it.description.split(" (")[0].split(" —")[0], int(it.quantity), int(it.rate))
                for it in inv.line_items] == [("CSE A", 40, 250), ("ECE B", 20, 300)]
        assert inv.total_amount == 16000 and inv.details["total_students"] == 60
        inv_id = inv.id
    pdf = admin.get(f"/invoices/{inv_id}/pdf")
    assert pdf.mimetype == "application/pdf"
    text = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.data)).pages)
    for want in ("Section / Particulars", "Fee / Student", "Taxable Value", "GST %", "CSE A", "CSE · III Year",
                 "ECE B", "16,000.00", "Rupees Sixteen Thousand Only"):
        assert want in text, want
    assert "SAC" not in text and "Placeholder" not in text
