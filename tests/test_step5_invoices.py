"""Step 5: invoices — drafts, layouts, numbering on issue, PDF, GST, payments, cancel, email, legacy import."""
from __future__ import annotations

import io
import re
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app.extensions import db
from tests.conftest import admin_login, login, make_user
from tests.test_step4_engagements import add_phase, make_engagement, phase_rows, receive


@pytest.fixture()
def admin(app):
    c = app.test_client()
    admin_login(app, c, "Abdul")
    return c


def _form(admin, url):
    """GET the invoice form and return its prefilled values as a dict ready to POST back."""
    from html.parser import HTMLParser

    class P(HTMLParser):
        def __init__(self):
            super().__init__(); self.data = {}; self._sel = None; self._ta = None
        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == "input" and a.get("name") and a.get("type") not in ("checkbox", "submit", "file"):
                self.data[a["name"]] = a.get("value", "")
            elif tag == "select":
                self._sel = a.get("name"); self.data.setdefault(self._sel, "")
            elif tag == "option" and self._sel and "selected" in a:
                self.data[self._sel] = a.get("value", "")
            elif tag == "textarea":
                self._ta = a.get("name"); self.data[self._ta] = ""
        def handle_endtag(self, tag):
            if tag == "select": self._sel = None
            if tag == "textarea": self._ta = None
        def handle_data(self, d):
            if self._ta: self.data[self._ta] += d
    res = admin.get(url)
    assert res.status_code == 200, res.data[:500]
    p = P(); p.feed(res.data.decode())
    return p.data


def _save(admin, url, data):
    res = admin.post(url, data=data)
    assert res.status_code == 302, re.findall(rb'flash-error">([^<]+)', res.data) or res.data[:800]
    return res.headers["Location"].rstrip("/").split("/")[-1]


def _inv(app, inv_id):
    from app.models import Invoice
    with app.app_context():
        inv = db.session.get(Invoice, uuid.UUID(inv_id))
        db.session.expunge(inv)
        return inv


def _sections(admin, eng, rows=(("AI", 46), ("AIML", 50))):
    base = dict(branch="", academic_year="", trainer_id="", start_date="", end_date="", delivery_mode="",
                status="completed", description="", budget="", per_student_cost="200")
    for title, n in rows:
        admin.post(f"/workshops/{eng.id}/sections/new", data={**base, "title": title, "student_count": str(n)})


# ------------------------------------------------------------------ workshop invoice end-to-end

def test_workshop_invoice_draft_issue_pdf(app, admin):
    eng = make_engagement(app, admin, "workshop", contract="19200")
    _sections(admin, eng)
    url = f"/invoices/new?engagement_id={eng.id}"
    data = _form(admin, url)
    assert data["layout"] == "workshop" and data["bill_to_attention"] == "Accounts Department"
    inv_id = _save(admin, url, data)
    inv = _inv(app, inv_id)
    assert (inv.status, inv.invoice_no, inv.total_amount) == ("draft", None, Decimal("19200.00"))
    assert inv.details["total_students"] == 96 and [s["name"] for s in inv.details["sections"]] == ["AI", "AIML"]

    preview = admin.get(f"/invoices/{inv_id}/pdf")
    assert preview.mimetype == "application/pdf" and preview.data.startswith(b"%PDF")

    admin.post(f"/invoices/{inv_id}/issue")
    inv = _inv(app, inv_id)
    assert inv.status == "issued" and re.fullmatch(r"FYNWS251128\d{3,}", inv.invoice_no)
    assert int(inv.invoice_no[len("FYNWS251128"):]) >= 3              # continues after the real FYNWS251128002
    assert inv.pdf_file_id is not None and inv.issued_at is not None
    pdf = admin.get(f"/invoices/{inv_id}/pdf?download=1")
    assert pdf.data.startswith(b"%PDF") and inv.invoice_no.encode() in pdf.headers["Content-Disposition"].encode()

    # issued = frozen
    res = admin.get(f"/invoices/{inv_id}/edit", follow_redirects=True)
    assert b"can&#39;t be edited" in res.data
    # appears on the workshop page
    assert inv.invoice_no.encode() in admin.get(f"/workshops/{eng.id}").data


def test_instalment_invoice_for_phase_once_only(app, admin):
    eng = make_engagement(app, admin, "program", contract="1100000")
    add_phase(admin, eng, "First Instalment Payment", "330000")
    pid = phase_rows(app, eng)[0]["id"]
    url = f"/invoices/new?engagement_id={eng.id}&phase_id={pid}"
    data = _form(admin, url)
    assert data["layout"] == "instalment"
    inv_id = _save(admin, url, {**data, "domain": "MERN Stack development with AI"})
    inv = _inv(app, inv_id)
    assert inv.details["instalment_pct"] == "30" and inv.total_amount == Decimal("330000.00")
    admin.post(f"/invoices/{inv_id}/issue")
    assert _inv(app, inv_id).invoice_no.startswith("FYNCL251128")
    again = admin.post(url, data=data)
    assert b"already invoiced" in again.data


def test_payment_on_phase_updates_invoice_status(app, admin):
    eng = make_engagement(app, admin, "project", contract="100000")
    add_phase(admin, eng, "Advance", "40000")
    pid = phase_rows(app, eng)[0]["id"]
    url = f"/invoices/new?engagement_id={eng.id}&phase_id={pid}"
    inv_id = _save(admin, url, _form(admin, url))
    admin.post(f"/invoices/{inv_id}/issue")
    receive(app, admin, eng, pid, "15000")
    assert _inv(app, inv_id).status == "partially_paid"
    receive(app, admin, eng, pid, "25000")
    assert _inv(app, inv_id).status == "paid"
    assert b"Paid" in admin.get(f"/invoices/{inv_id}").data
    # /receive on a phase invoice goes to the phase
    assert f"/phases/{pid}/receive" in admin.get(f"/invoices/{inv_id}/receive").headers["Location"]


# ------------------------------------------------------------------ standalone, GST, payments, cancel

def _standalone(app, admin, **over):
    from tests.test_step4_engagements import _client_id
    cid = _client_id(app, admin)
    url = f"/invoices/new?client_id={cid}"
    data = _form(admin, url)
    data.update({"layout": "itemized", "lines-0-description": "Website maintenance", "lines-0-quantity": "1",
                 "lines-0-rate": "10000", "lines-1-description": "Hosting", "lines-1-quantity": "3",
                 "lines-1-rate": "1500"})
    data.update(over)
    return url, data


def test_gst_requires_company_gstin_and_splits_by_state(app, admin):
    from app.models import CompanySettings, TaxRate
    with app.app_context():
        gst18 = str(db.session.scalars(select(TaxRate.id).where(TaxRate.rate == 18)).first())
    url, data = _standalone(app, admin, tax_rate_id=gst18, place_of_supply="37")
    assert b"no GSTIN" in admin.post(url, data=data).data
    with app.app_context():
        c = db.session.get(CompanySettings, 1); c.gstin = "37AAKFF9544Q1Z5"; db.session.commit()
    try:
        inv = _inv(app, _save(admin, url, data))                                  # Andhra → Andhra: CGST + SGST
        assert (inv.taxable_amount, inv.cgst_amount, inv.sgst_amount, inv.igst_amount, inv.total_amount) == (
            Decimal("14500.00"), Decimal("1305.00"), Decimal("1305.00"), Decimal("0.00"), Decimal("17110.00"))
        url2, data2 = _standalone(app, admin, tax_rate_id=gst18, place_of_supply="36")
        inv2 = _inv(app, _save(admin, url2, data2))                               # Telangana: IGST
        assert (inv2.igst_amount, inv2.cgst_amount) == (Decimal("2610.00"), Decimal("0.00"))
    finally:
        with app.app_context():
            c = db.session.get(CompanySettings, 1); c.gstin = None; db.session.commit()


def test_standalone_payment_cancel_rules(app, admin, outbox):
    from app.models import Receipt, Transaction
    url, data = _standalone(app, admin)
    inv_id = _save(admin, url, data)
    admin.post(f"/invoices/{inv_id}/issue")
    inv = _inv(app, inv_id)
    assert inv.invoice_no.startswith("FYNOT251128") and inv.total_amount == Decimal("14500.00")

    # email with the PDF attached
    admin.post(f"/invoices/{inv_id}/email", data={"to": "accounts@client.example.com", "cc": "",
                                                  "subject": f"Invoice {inv.invoice_no}", "message": "Please pay."})
    assert outbox[-1]["to"] == "accounts@client.example.com"
    assert outbox[-1]["attachments"][0][0] == f"{inv.invoice_no}.pdf"

    # pay part, then try to cancel → blocked
    form = admin.get(f"/invoices/{inv_id}/receive").data.decode()
    key = re.search(r'name="r-idempotency_key" type="hidden" value="([0-9a-f]+)"', form).group(1)
    from tests.test_step4_engagements import _bank_id
    admin.post(f"/invoices/{inv_id}/receive", data={"r-amount": "4500", "r-received_date": "2026-11-20",
               "r-bank_account_id": _bank_id(app), "r-payment_method": "UPI", "r-reference_no": "",
               "r-description": "", "r-idempotency_key": key})
    assert _inv(app, inv_id).status == "partially_paid"
    with app.app_context():
        r = db.session.scalars(select(Receipt).where(Receipt.idempotency_key == key)).one()
        t = db.session.scalars(select(Transaction).where(Transaction.source_id == r.id)).one()
        assert t.amount == Decimal("4500.00") and t.direction == "credit"
    assert b"Reverse them first" in admin.post(f"/invoices/{inv_id}/cancel", data={"reason": "Wrong client"},
                                               follow_redirects=True).data
    # reverse payment, then cancel works; number stays used
    from app.models import User
    from app.services.receipts import reverse_receipt
    with app.app_context():
        reverse_receipt(db.session.get(Receipt, r.id), "Paid by mistake", db.session.scalars(select(User)).first())
        db.session.commit()
    assert _inv(app, inv_id).status == "issued"
    assert b"reason is required" in admin.post(f"/invoices/{inv_id}/cancel", data={"reason": ""},
                                               follow_redirects=True).data
    admin.post(f"/invoices/{inv_id}/cancel", data={"reason": "Raised to the wrong client"})
    inv2 = _inv(app, inv_id)
    assert inv2.status == "cancelled" and inv2.invoice_no == inv.invoice_no and inv2.cancel_reason


def test_drafts_use_no_number_and_can_be_deleted(app, admin):
    from app.services.numbering import format_number
    url, data = _standalone(app, admin)
    inv_id = _save(admin, url, data)
    assert admin.post(f"/invoices/{inv_id}/delete").status_code == 302
    assert admin.get(f"/invoices/{inv_id}").status_code == 404


# ------------------------------------------------------------------ legacy import

def test_legacy_import_preview_then_import_moves_numbering(app, admin):
    from app.models import Invoice
    token = uuid.uuid4().hex[:6]
    big = 900 + int(token, 16) % 90
    csv = (f"invoice_no,invoice_date,client_name,amount,amount_received\n"
           f"FYNWS251128{big},02-04-2026,Legacy College {token},19200,19200\n"
           f"FYNCL2511289{big % 10},10-sep-2026,Legacy Agency {token},330000,100000\n"
           f"BAD-1,31-02-2026,,abc,\n").encode()
    preview = admin.post("/invoices/import", data={"file": (io.BytesIO(csv), "old.csv")},
                         content_type="multipart/form-data")
    assert b"need fixing" in preview.data and b"invalid date" in preview.data
    good = b"\n".join(csv.splitlines()[:3])
    preview = admin.post("/invoices/import", data={"file": (io.BytesIO(good), "old.csv")}, content_type="multipart/form-data")
    assert b"Ready to import" in preview.data and b"new client will be created" in preview.data
    res = admin.post("/invoices/import", data={"file": (io.BytesIO(good), "old.csv"), "confirm": "y"},
                     content_type="multipart/form-data")
    assert res.status_code == 302
    with app.app_context():
        a = db.session.scalars(select(Invoice).where(Invoice.invoice_no == f"FYNWS251128{big}")).one()
        assert (a.source, a.status) == ("imported", "paid")
        b = db.session.scalars(select(Invoice).where(Invoice.invoice_no == f"FYNCL2511289{big % 10}")).one()
        assert b.status == "partially_paid"
        nxt = db.session.execute(text("SELECT last_value FROM document_sequences WHERE series_code='INV_WORKSHOP'")).scalar()
        assert nxt >= big
        # imported receipts never hit the ledger (already in the opening balance)
        assert db.session.execute(text("SELECT count(*) FROM transactions t JOIN receipts r ON r.id = t.source_id "
                                       "WHERE r.idempotency_key LIKE 'import:%'")).scalar() == 0
    # importing the same numbers again is refused
    again = admin.post("/invoices/import", data={"file": (io.BytesIO(good), "old.csv")}, content_type="multipart/form-data")
    assert b"already exists" in again.data


def test_employee_cannot_reach_invoices(app):
    _, email = make_user(app)
    emp = app.test_client()
    login(emp, email)
    for url in ("/invoices/", "/invoices/new", "/invoices/import"):
        assert emp.get(url).status_code == 403
