"""Step 4: engagements, payment phases, receipts → ledger (partial, duplicate-safe, reversible), sections, ledger UI."""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text

from app.extensions import db
from tests.conftest import admin_login, login, make_user

TYPES = {"project": "projects", "workshop": "workshops", "program": "programs", "event": "events"}


@pytest.fixture()
def admin(app):
    c = app.test_client()
    admin_login(app, c, "Eswar")
    return c


def _bank_id(app):
    from app.models import BankAccount
    with app.app_context():
        return str(db.session.scalars(select(BankAccount.id).where(BankAccount.is_active.is_(True))).first())


def _client_id(app, admin):
    name = f"Client {uuid.uuid4().hex[:12]}"
    admin.post("/clients/new", data=dict(name=name, org_type="college", state_code="37", pincode="",
                                         gstin="", pan=""))
    from app.models import Client
    with app.app_context():
        return str(db.session.scalars(select(Client.id).where(Client.name == name)).one())


def make_engagement(app, admin, etype="workshop", contract="30000", **over):
    title = f"{etype.title()} {uuid.uuid4().hex[:10]}"
    data = dict(title=title, description="", category="", client_id=_client_id(app, admin), primary_contact_id="",
                coordinator_id="", start_date="2026-03-02", end_date="2026-03-07", status="active",
                delivery_mode="offline", location="Narasaraopet", participant_count="", contract_value=contract,
                per_student_cost="200", tax_rate_id="", notes="")
    data.update(over)
    res = admin.post(f"/{TYPES[etype]}/new", data=data)
    assert res.status_code == 302, res.data[:2000]
    from app.models import Engagement
    with app.app_context():
        return db.session.scalars(select(Engagement).where(Engagement.title == title)).one()


def add_phase(admin, eng, name="Phase 1", amount="30000", due="2026-12-10"):
    return admin.post(f"/{TYPES[eng.type]}/{eng.id}/phases",
                      data={"ph-name": name, "ph-expected_amount": amount, "ph-expected_date": due})


def phase_rows(app, eng):
    with app.app_context():
        return [dict(r) for r in db.session.execute(
            text("SELECT * FROM v_payment_phase_status WHERE engagement_id=:e ORDER BY seq"), {"e": eng.id}).mappings()]


def receive(app, admin, eng, phase_id, amount, key=None, ref="", confirm=False, date="2026-11-20"):
    data = {"r-amount": amount, "r-received_date": date, "r-bank_account_id": _bank_id(app),
            "r-payment_method": "UPI", "r-reference_no": ref, "r-description": "",
            "r-idempotency_key": key or uuid.uuid4().hex}
    if confirm:
        data["r-confirm_duplicate_reference"] = "y"
    return admin.post(f"/{TYPES[eng.type]}/{eng.id}/phases/{phase_id}/receive", data=data)


# ------------------------------------------------------------------ pages & access

@pytest.mark.parametrize("etype", list(TYPES))
def test_each_type_has_list_new_and_detail_pages(app, admin, etype):
    assert admin.get(f"/{TYPES[etype]}/").status_code == 200
    assert admin.get(f"/{TYPES[etype]}/new").status_code == 200
    eng = make_engagement(app, admin, etype)
    prefix = {"project": "PR-", "workshop": "WS-", "program": "CL-", "event": "ET-"}[etype]
    assert eng.code.startswith(prefix + "26")
    for tab in ("overview", "payments", "team", "updates", "history") + (("sections",) if etype == "workshop" else ()):
        assert admin.get(f"/{TYPES[etype]}/{eng.id}?tab={tab}").status_code == 200, tab
    # a workshop id is not reachable under /projects
    other = "projects" if etype != "project" else "workshops"
    assert admin.get(f"/{other}/{eng.id}").status_code == 404


def test_employee_blocked_from_engagements_and_ledger(app, admin):
    eng = make_engagement(app, admin)
    _, email = make_user(app)
    emp = app.test_client()
    login(emp, email)
    for url in ["/projects/", "/workshops/", "/programs/", "/events/", f"/workshops/{eng.id}", "/transactions/",
                "/transactions/new"]:
        assert emp.get(url).status_code == 403, url
    assert emp.post(f"/workshops/{eng.id}/phases", data={"ph-name": "x", "ph-expected_amount": "1"}).status_code == 403


# ------------------------------------------------------------------ phases

def test_phases_cannot_exceed_contract(app, admin):
    eng = make_engagement(app, admin, contract="30000")
    add_phase(admin, eng, "Advance", "20000")
    res = add_phase(admin, eng, "Final", "15000")
    assert res.status_code == 302
    assert [p["name"] for p in phase_rows(app, eng)] == ["Advance"]
    assert b"more than the contract value" in admin.get(f"/workshops/{eng.id}?tab=payments").data


# ------------------------------------------------------------------ the PRD partial-payment example

def test_partial_payment_posts_ledger_once_and_leaves_balance(app, admin):
    from app.models import Receipt, Transaction
    eng = make_engagement(app, admin, contract="30000")
    add_phase(admin, eng, "Phase 1", "30000")
    phase = phase_rows(app, eng)[0]

    key = uuid.uuid4().hex
    assert receive(app, admin, eng, phase["id"], "20000", key=key).status_code == 302
    again = receive(app, admin, eng, phase["id"], "20000", key=key)          # double-click / resubmit
    assert again.status_code == 302

    p = phase_rows(app, eng)[0]
    assert (p["amount_received"], p["balance"], p["payment_status"]) == (Decimal("20000.00"), Decimal("10000.00"), "partial")
    with app.app_context():
        receipts = db.session.scalars(select(Receipt).where(Receipt.engagement_id == eng.id)).all()
        assert len(receipts) == 1 and receipts[0].receipt_no.startswith("FYNRC251128")
        txns = db.session.scalars(select(Transaction).where(Transaction.engagement_id == eng.id)).all()
        assert len(txns) == 1
        t = txns[0]
        assert (t.direction, t.amount, t.source_type, t.source_id) == ("credit", Decimal("20000.00"), "receipt", receipts[0].id)
        fin = db.session.execute(text("SELECT cash_received, pending FROM v_engagement_financials WHERE engagement_id=:e"),
                                 {"e": eng.id}).one()
        assert fin == (Decimal("20000.00"), Decimal("10000.00"))

    assert receive(app, admin, eng, phase["id"], "10000").status_code == 302
    assert phase_rows(app, eng)[0]["payment_status"] == "received"


def test_overpayment_and_future_date_rejected(app, admin):
    eng = make_engagement(app, admin, contract="30000")
    add_phase(admin, eng, "Phase 1", "30000")
    phase = phase_rows(app, eng)[0]
    assert b"more than the" in receive(app, admin, eng, phase["id"], "30000.01").data
    assert b"can&#39;t be in the future" in receive(app, admin, eng, phase["id"], "100", date="2099-01-01").data
    assert phase_rows(app, eng)[0]["amount_received"] == 0


def test_duplicate_reference_needs_confirmation(app, admin):
    eng = make_engagement(app, admin, contract="30000")
    add_phase(admin, eng, "Phase 1", "30000")
    pid = phase_rows(app, eng)[0]["id"]
    ref = f"UTR{uuid.uuid4().hex[:10].upper()}"
    receive(app, admin, eng, pid, "5000", ref=ref)
    warn = receive(app, admin, eng, pid, "5000", ref=ref)
    assert warn.status_code == 200 and b"already recorded" in warn.data
    assert phase_rows(app, eng)[0]["amount_received"] == Decimal("5000.00")
    assert receive(app, admin, eng, pid, "5000", ref=ref, confirm=True).status_code == 302
    assert phase_rows(app, eng)[0]["amount_received"] == Decimal("10000.00")


def test_reversing_a_payment_restores_balance_and_ledger(app, admin):
    from app.models import Receipt, Transaction
    eng = make_engagement(app, admin, contract="30000")
    add_phase(admin, eng, "Phase 1", "30000")
    pid = phase_rows(app, eng)[0]["id"]
    receive(app, admin, eng, pid, "12000")
    with app.app_context():
        r = db.session.scalars(select(Receipt).where(Receipt.engagement_id == eng.id)).one()
    assert b"reason is required" in admin.post(f"/workshops/{eng.id}/receipts/{r.id}/reverse", data={"reason": ""},
                                               follow_redirects=True).data
    admin.post(f"/workshops/{eng.id}/receipts/{r.id}/reverse", data={"reason": "Cheque bounced"})
    p = phase_rows(app, eng)[0]
    assert (p["amount_received"], p["payment_status"]) == (Decimal("0"), "pending")
    with app.app_context():
        txns = db.session.scalars(select(Transaction).where(Transaction.engagement_id == eng.id)
                                  .order_by(Transaction.created_at)).all()
        assert [(t.direction, t.status, t.source_type) for t in txns] == [("credit", "reversed", "receipt"),
                                                                           ("debit", "posted", "reversal")]
        net = sum(t.amount if t.direction == "credit" else -t.amount for t in txns)
        assert net == 0
        assert db.session.get(Receipt, r.id).reversal_reason == "Cheque bounced"


def test_contract_and_phase_cannot_drop_below_received(app, admin):
    eng = make_engagement(app, admin, contract="30000")
    add_phase(admin, eng, "Phase 1", "30000")
    pid = phase_rows(app, eng)[0]["id"]
    receive(app, admin, eng, pid, "20000")
    res = admin.post(f"/workshops/{eng.id}/phases/{pid}",
                     data={"ph-name": "Phase 1", "ph-expected_amount": "15000", "ph-expected_date": ""})
    assert b"already been received" in res.data
    res = admin.post(f"/workshops/{eng.id}/edit", data=dict(title=eng.title, status="active", contract_value="10000",
                                                            client_id="", primary_contact_id="", coordinator_id="",
                                                            tax_rate_id="", category="", delivery_mode=""))
    assert b"already received" in res.data
    assert b"can&#39;t be deleted" in admin.post(f"/workshops/{eng.id}/phases/{pid}/delete", follow_redirects=True).data


# ------------------------------------------------------------------ workshop sections (PRD §6.4)

def test_sections_total_students_and_budget(app, admin):
    from app.models import Engagement
    eng = make_engagement(app, admin, "workshop", contract="0", per_student_cost="200")
    base = dict(branch="", academic_year="III Year", trainer_id="", start_date="", end_date="", delivery_mode="",
                status="active", description="", budget="")
    admin.post(f"/workshops/{eng.id}/sections/new", data={**base, "title": "AI", "student_count": "46", "per_student_cost": "200"})
    admin.post(f"/workshops/{eng.id}/sections/new", data={**base, "title": "AIML", "student_count": "50", "per_student_cost": "200"})
    page = admin.get(f"/workshops/{eng.id}?tab=sections").data
    assert b"Total \xc2\xb7 2 sections" in page and b"19,200" in page
    admin.post(f"/workshops/{eng.id}/sections/sync-contract")
    with app.app_context():
        e = db.session.get(Engagement, eng.id)
        assert (e.participant_count, e.contract_value) == (96, Decimal("19200.00"))


# ------------------------------------------------------------------ progress

def test_progress_update_reaching_100_completes(app, admin):
    from app.models import Engagement
    eng = make_engagement(app, admin, "project", contract="100000")
    admin.post(f"/projects/{eng.id}/updates", data={"u-progress_pct": "60", "u-stage": "Development",
                                                    "u-description": "Backend done", "u-update_date": "2026-11-20"})
    with app.app_context():
        assert db.session.get(Engagement, eng.id).progress_pct == 60
    admin.post(f"/projects/{eng.id}/updates", data={"u-progress_pct": "100", "u-stage": "Delivered",
                                                    "u-description": "Handed over", "u-update_date": "2026-11-21"})
    with app.app_context():
        e = db.session.get(Engagement, eng.id)
        assert (e.status, str(e.actual_end_date)) == ("completed", "2026-11-21")


# ------------------------------------------------------------------ ledger UI

def _category_id(app, code):
    from app.models import FinanceCategory
    with app.app_context():
        return str(db.session.scalars(select(FinanceCategory.id).where(FinanceCategory.code == code)).one())


def test_manual_entry_reverse_and_edit(app, admin):
    from app.models import ActivityLog, Transaction
    key = uuid.uuid4().hex
    desc = f"Zoom subscription {uuid.uuid4().hex[:6]}"
    data = {"direction": "debit", "category_id": _category_id(app, "software"), "bank_account_id": _bank_id(app),
            "amount": "1499", "txn_date": "2026-11-15", "description": desc, "counterparty_name": "Zoom",
            "payment_method": "Card", "reference_no": "", "engagement_id": "", "idempotency_key": key}
    assert admin.post("/transactions/new", data=data).status_code == 302
    admin.post("/transactions/new", data=data)                                     # resubmit → no duplicate
    wrong_dir = admin.post("/transactions/new", data={**data, "idempotency_key": uuid.uuid4().hex,
                                                       "category_id": _category_id(app, "other_income")})
    assert b"is a income category" in wrong_dir.data
    with app.app_context():
        t = db.session.scalars(select(Transaction).where(Transaction.description == desc)).one()
    assert admin.get(f"/transactions/{t.id}").status_code == 200
    admin.post(f"/transactions/{t.id}", data={"description": desc + " (annual)", "category_id": _category_id(app, "software"),
                                              "counterparty_name": "Zoom", "payment_method": "Card", "reference_no": "",
                                              "reason": "Clarified plan"})
    admin.post(f"/transactions/{t.id}/reverse", data={"reason": "Refunded by vendor"})
    with app.app_context():
        t = db.session.get(Transaction, t.id)
        assert t.status == "reversed" and t.description.endswith("(annual)")
        log = db.session.scalars(select(ActivityLog).where(ActivityLog.entity_id == t.id, ActivityLog.action == "update")).one()
        assert log.reason == "Clarified plan"
    assert b"already reversed" in admin.post(f"/transactions/{t.id}/reverse", data={"reason": "again"},
                                             follow_redirects=True).data


def test_receipt_ledger_entry_cannot_be_reversed_directly(app, admin):
    from app.models import Transaction
    eng = make_engagement(app, admin, contract="5000")
    add_phase(admin, eng, "Full", "5000")
    receive(app, admin, eng, phase_rows(app, eng)[0]["id"], "5000")
    with app.app_context():
        t = db.session.scalars(select(Transaction).where(Transaction.engagement_id == eng.id)).one()
    res = admin.post(f"/transactions/{t.id}/reverse", data={"reason": "x"}, follow_redirects=True)
    assert b"Reverse the payment from its project" in res.data


def test_dashboards_show_received_and_pending(app, admin):
    eng = make_engagement(app, admin, "event", contract="50000")
    add_phase(admin, eng, "Advance", "25000")
    receive(app, admin, eng, phase_rows(app, eng)[0]["id"], "25000")
    assert admin.get("/events/").status_code == 200
    home = admin.get("/dashboard/").data
    assert b"Cash received" in home and b"Pending receivables" in home
    client_page = admin.get(f"/clients/{eng.client_id}").data
    assert eng.code.encode() in client_page
