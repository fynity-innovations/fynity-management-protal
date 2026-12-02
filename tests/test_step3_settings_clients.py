"""Step 3: company settings, uploads, bank accounts, lists, numbering, clients/contacts/vendors."""
from __future__ import annotations

import base64
import io
import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app.extensions import db
from tests.conftest import admin_login, login, make_user

# 1×1 transparent PNG
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=")


@pytest.fixture()
def admin(app):
    c = app.test_client()
    admin_login(app, c, "Roshan")
    return c


def uniq(word="Org"):
    return f"{word} {uuid.uuid4().hex[:12]}"


def _company_payload(**over):
    data = dict(legal_name="Fynity Innovations LLP", display_name="Fynity", address_line1="12-965, 6th Line, Maddinagar",
                address_line2="Chilakaluripet", city="Palnadu (Dist)", state_code="37", pincode="522616",
                email="support@fynityinnovations.com", secondary_email="", accounts_email="", phone="+91 94932 07300",
                website="www.fynityinnovations.com", pan="AAKFF9544Q", gstin="", llpin="", signatory_name="Roshan",
                signatory_designation="Partner", fy_start_month="4", invoice_terms="", invoice_footer="")
    data.update(over)
    return data


# ------------------------------------------------------------------ company & uploads

def test_company_update_validates_and_audits(app, admin):
    from app.models import ActivityLog, CompanySettings
    res = admin.post("/settings/company", data=_company_payload(pan="BADPAN"))
    assert b"valid PAN" in res.data
    res = admin.post("/settings/company", data=_company_payload(signatory_designation="Designated Partner"))
    assert res.status_code == 302
    with app.app_context():
        c = db.session.get(CompanySettings, 1)
        assert c.signatory_designation == "Designated Partner" and c.state == "Andhra Pradesh"
        log = db.session.scalars(select(ActivityLog).where(ActivityLog.entity_type == "company_settings")
                                 .order_by(ActivityLog.id.desc())).first()
        assert log.new_values["signatory_designation"] == "Designated Partner"


def test_logo_upload_is_private_and_type_checked(app, admin):
    from app.models import CompanySettings
    fake = admin.post("/settings/company", content_type="multipart/form-data",
                      data={**_company_payload(), "logo": (io.BytesIO(b"<svg onload=alert(1)>"), "logo.png")})
    assert b"Unsupported file type" in fake.data

    res = admin.post("/settings/company", content_type="multipart/form-data",
                     data={**_company_payload(), "logo": (io.BytesIO(PNG), "fynity-logo.png")})
    assert res.status_code == 302
    with app.app_context():
        file_id = db.session.get(CompanySettings, 1).logo_file_id
    assert file_id
    got = admin.get(f"/files/{file_id}")
    assert got.status_code == 200 and got.mimetype == "image/png" and got.data == PNG

    assert app.test_client().get(f"/files/{file_id}").status_code == 302          # not signed in
    _, email = make_user(app)
    emp = app.test_client()
    login(emp, email)
    assert emp.get(f"/files/{file_id}").status_code == 403                         # employee


# ------------------------------------------------------------------ bank accounts

def _bank(**over):
    data = dict(name=uniq("Bank"), kind="bank", bank_name="ICICI", branch="Guntur", account_no="000401234567",
                account_no_confirm="000401234567", ifsc="ICIC0000004", upi_id="", opening_balance="125000.50",
                opening_date="2026-04-01", is_active="y")
    data.update(over)
    return data


def test_bank_account_encrypted_and_balance_view(app, admin):
    from app.models import BankAccount
    from app.security.crypto import decrypt
    assert b"don&#39;t match" in admin.post("/settings/banks/new", data=_bank(account_no_confirm="999")).data
    assert b"valid 11-character IFSC" in admin.post("/settings/banks/new", data=_bank(ifsc="ICIC1234")).data

    payload = _bank()
    assert admin.post("/settings/banks/new", data=payload).status_code == 302
    with app.app_context():
        b = db.session.scalars(select(BankAccount).where(BankAccount.name == payload["name"])).one()
        assert decrypt(b.account_no_enc) == "000401234567" and b.account_last4 == "4567"
        bal = db.session.execute(text("SELECT balance FROM v_bank_balances WHERE id=:i"), {"i": b.id}).scalar()
        assert bal == Decimal("125000.50")
    page = admin.get("/settings/banks").data
    assert b"XXXXXX4567" in page and b"000401234567" not in page


def test_only_one_bank_printed_on_invoices(app, admin):
    from app.models import BankAccount
    a, b = _bank(show_on_invoice="y"), _bank(show_on_invoice="y")
    admin.post("/settings/banks/new", data=a)
    admin.post("/settings/banks/new", data=b)
    with app.app_context():
        flagged = db.session.scalars(select(BankAccount.name).where(BankAccount.show_on_invoice.is_(True))).all()
    assert flagged == [b["name"]]


def test_opening_balance_locked_after_transactions(app, admin):
    from app.models import BankAccount, FinanceCategory, Transaction
    payload = _bank()
    admin.post("/settings/banks/new", data=payload)
    with app.app_context():
        bank = db.session.scalars(select(BankAccount).where(BankAccount.name == payload["name"])).one()
        cat = db.session.scalars(select(FinanceCategory).where(FinanceCategory.code == "other_income")).one()
        db.session.add(Transaction(txn_no=uniq("TX"), txn_date=date(2026, 5, 1), direction="credit",
                                   amount=Decimal("1000"), bank_account_id=bank.id, category_id=cat.id,
                                   description="test", source_type="manual"))
        db.session.commit()
        bank_id = bank.id
    res = admin.post(f"/settings/banks/{bank_id}", data=_bank(name=payload["name"], account_no="", account_no_confirm="",
                                                              opening_balance="1"))
    assert b"can&#39;t change once transactions" in res.data


# ------------------------------------------------------------------ lists & numbering

def test_lists_add_duplicate_and_toggle(app, admin):
    from app.models import MasterOption
    label = uniq("Designation")
    assert admin.post("/settings/lists/add/option", data={"opt-list_code": "designation", "opt-label": label}).status_code == 302
    res = admin.post("/settings/lists/add/option", data={"opt-list_code": "designation", "opt-label": label},
                     follow_redirects=True)
    assert b"already in the list" in res.data
    with app.app_context():
        opt = db.session.scalars(select(MasterOption).where(MasterOption.label == label)).one()
        oid = opt.id
    admin.post(f"/settings/lists/toggle/option/{oid}")
    with app.app_context():
        assert db.session.get(MasterOption, oid).is_active is False
    assert admin.post("/settings/lists/add/category",
                      data={"cat-direction": "debit", "cat-name": uniq("Venue hire"), "cat-is_operating": "y"}).status_code == 302


def test_numbering_moves_forward_only(app, admin):
    page = admin.post("/settings/numbering/INV_OTHER",
                      data={"s-INV_OTHER-prefix": "FYNOT251128", "s-INV_OTHER-seq_width": "2",
                            "s-INV_OTHER-start_after": "40"}, follow_redirects=True)
    assert b"FYNOT25112841" in page.data
    back = admin.post("/settings/numbering/INV_OTHER",
                      data={"s-INV_OTHER-prefix": "FYNOT251128", "s-INV_OTHER-seq_width": "2",
                            "s-INV_OTHER-start_after": "5"}, follow_redirects=True)
    assert b"can&#39;t go back" in back.data
    bad = admin.post("/settings/numbering/INV_OTHER",
                     data={"s-INV_OTHER-prefix": "FYN OT!", "s-INV_OTHER-seq_width": "2"}, follow_redirects=True)
    assert b"Prefix: 1" in bad.data


def test_employee_cannot_reach_settings_or_clients(app):
    _, email = make_user(app)
    emp = app.test_client()
    login(emp, email)
    for url in ("/settings/company", "/settings/banks", "/settings/lists", "/settings/numbering", "/clients",
                "/clients/new", "/vendors"):
        assert emp.get(url).status_code == 403, url
    assert emp.post("/clients/new", data={"name": "X", "org_type": "college"}).status_code == 403


# ------------------------------------------------------------------ clients

def _client(**over):
    data = dict(name=uniq(), org_type="college", website="", email="", phone="", alt_phone="", address_line1="",
                address_line2="", city="Narasaraopet", state_code="37", pincode="522601", gstin="", pan="", notes="")
    data.update(over)
    return data


def _get_client(app, name):
    from app.models import Client
    with app.app_context():
        return db.session.scalars(select(Client).where(Client.name == name)).one_or_none()


def test_create_client_gets_code_and_detail_page(app, admin):
    payload = _client()
    res = admin.post("/clients/new", data=payload)
    assert res.status_code == 302
    c = _get_client(app, payload["name"])
    assert c.client_code.startswith("CLT") and len(c.client_code) == 7 and c.state == "Andhra Pradesh"
    page = admin.get(f"/clients/{c.id}")
    assert page.status_code == 200 and payload["name"].encode() in page.data


def test_similar_name_warns_then_allows_with_confirmation(app, admin):
    token = uuid.uuid4().hex[:8]
    admin.post("/clients/new", data=_client(name=f"Eswar College of Engineering {token}"))
    similar = _client(name=f"Eswar Engineering College {token}")
    res = admin.post("/clients/new", data=similar)
    assert res.status_code == 200 and b"This may already exist" in res.data and b"similar name" in res.data
    assert _get_client(app, similar["name"]) is None
    res = admin.post("/clients/new", data={**similar, "confirm_not_duplicate": "y"})
    assert res.status_code == 302 and _get_client(app, similar["name"]) is not None


def test_same_gstin_is_blocked_and_state_follows_gstin(app, admin):
    gstin = f"37ABCDE{uuid.uuid4().int % 10000:04d}F1Z5"
    first = _client(gstin=gstin, state_code="")
    admin.post("/clients/new", data=first)
    c = _get_client(app, first["name"])
    assert c.state_code == "37" and c.state == "Andhra Pradesh"
    res = admin.post("/clients/new", data=_client(gstin=gstin, confirm_not_duplicate="y"))
    assert b"already exists" in res.data
    mismatch = admin.post("/clients/new", data=_client(gstin=f"36ABCDE{uuid.uuid4().int % 10000:04d}F1Z5", state_code="37"))
    assert b"belongs to Telangana" in mismatch.data


def test_contacts_primary_is_exclusive_and_removal_logged(app, admin):
    from app.models import ActivityLog, ClientContact
    payload = _client()
    admin.post("/clients/new", data=payload)
    c = _get_client(app, payload["name"])
    base = dict(designation="", email="", phone="9876543210", alt_phone="", notes="")
    admin.post(f"/clients/{c.id}/contacts/new", data={**base, "name": "Principal Rao", "contact_role": "principal", "is_primary": "y"})
    admin.post(f"/clients/{c.id}/contacts/new", data={**base, "name": "TPO Lakshmi", "contact_role": "placement_officer", "is_primary": "y"})
    with app.app_context():
        rows = db.session.scalars(select(ClientContact).where(ClientContact.client_id == c.id)).all()
        primaries = [r.name for r in rows if r.is_primary]
        rao = next(r for r in rows if r.name == "Principal Rao")
    assert primaries == ["TPO Lakshmi"]
    admin.post(f"/clients/{c.id}/contacts/{rao.id}/remove", follow_redirects=True)   # consumes the flash
    with app.app_context():
        actions = db.session.scalars(select(ActivityLog.action).where(ActivityLog.entity_id == c.id)).all()
    assert {"create", "add_contact", "remove_contact"} <= set(actions)
    contacts_card = admin.get(f"/clients/{c.id}").data.split(b'id="contacts"')[1].split(b"</section>")[0]
    assert b"TPO Lakshmi" in contacts_card and b"Principal Rao" not in contacts_card


def test_interaction_archive_and_search(app, admin):
    payload = _client(city="Paderu")
    admin.post("/clients/new", data=payload)
    c = _get_client(app, payload["name"])
    res = admin.post(f"/clients/{c.id}/interactions",
                     data={"it-kind": "meeting", "it-occurred_at": "2026-11-20T11:30", "it-summary": "Discussed MERN fellowship",
                           "it-contact_id": "", "it-next_follow_up": "2026-11-27"})
    assert res.status_code == 302
    assert b"Discussed MERN fellowship" in admin.get(f"/clients/{c.id}").data
    assert payload["name"].encode() in admin.get(f"/clients?q={payload['name'][-12:]}").data
    admin.post(f"/clients/{c.id}/archive", follow_redirects=True)
    assert payload["name"].encode() not in admin.get("/clients?show=active").data
    assert payload["name"].encode() in admin.get("/clients?show=archived").data


# ------------------------------------------------------------------ vendors

def test_vendor_create_and_duplicate_warning(app, admin):
    name = uniq("Travels")
    base = dict(email="", phone="9000000000", address="Guntur", gstin="", pan="", notes="")
    assert admin.post("/vendors/new", data={**base, "name": name}).status_code == 302
    again = admin.post("/vendors/new", data={**base, "name": name + " "})
    assert b"This may already exist" in again.data
    assert name.encode() in admin.get("/vendors").data
