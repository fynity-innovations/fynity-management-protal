"""Step 7: expenses, claims & reimbursements, vendor bills, salary structures & payslips."""
from __future__ import annotations

import re
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app.extensions import db
from tests.conftest import admin_login, login
from tests.test_step4_engagements import _bank_id, _category_id
from tests.test_step6_people import _approved_employee


@pytest.fixture()
def admin(app):
    c = app.test_client()
    admin_login(app, c, "Eswar")
    return c


def _uid(app, name):
    from app.models import User
    with app.app_context():
        return str(db.session.scalars(select(User.id).where(User.full_name == name, User.role == "admin")).one())


def _expense(admin, app, **over):
    data = {"expense_date": "2026-11-10", "category_id": _category_id(app, "travel"), "description": f"Cab {uuid.uuid4().hex[:6]}",
            "amount": "850", "engagement_id": "", "paid_source": "company_account", "bank_account_id": _bank_id(app),
            "paid_by_user_id": "", "submit_claim": "y", "payment_method": "UPI", "reference_no": "", "notes": "",
            "idempotency_key": uuid.uuid4().hex, **over}
    res = admin.post("/expenses/new", data=data)
    assert res.status_code == 302, re.findall(rb'flash-error">([^<]+)', res.data)
    from app.models import Expense
    with app.app_context():
        e = db.session.scalars(select(Expense).where(Expense.description == data["description"])).one()
        db.session.expunge(e)
        return e


def _txns_for(app, source_id):
    from app.models import Transaction
    with app.app_context():
        return db.session.scalars(select(Transaction).where(Transaction.source_id == source_id)).all()


# ------------------------------------------------------------------ expenses & claims

def test_company_expense_hits_ledger_and_cancel_reverses(app, admin):
    e = _expense(admin, app)
    assert e.claim_status == "not_applicable"
    t = _txns_for(app, e.id)
    assert len(t) == 1 and (t[0].direction, t[0].amount) == ("debit", Decimal("850.00"))
    admin.post(f"/expenses/{e.id}", data={"action": "cancel", "cx-reason": "Duplicate entry"})
    from app.models import Transaction
    with app.app_context():
        assert db.session.get(Transaction, t[0].id).status == "reversed"


def test_founder_claim_needs_other_admin_and_payout_posts_once(app, admin):
    from app.models import Expense, Reimbursement
    roshan = _uid(app, "Roshan")
    e = _expense(admin, app, paid_source="founder_personal", paid_by_user_id=roshan, bank_account_id="",
                 amount="2400", description=f"Hotel {uuid.uuid4().hex[:6]}")
    assert e.claim_status == "submitted" and _txns_for(app, e.id) == []          # no ledger entry for personal money
    # Roshan can't approve his own claim
    r_client = app.test_client(); admin_login(app, r_client, "Roshan")
    assert b"Another administrator" in r_client.post(f"/expenses/{e.id}", data={"action": "approve", "rv-note": ""},
                                                       follow_redirects=True).data
    admin.post(f"/expenses/{e.id}", data={"action": "approve", "rv-note": ""})     # Eswar approves
    page = admin.get("/expenses/payouts").data.decode()
    key = re.search(r'name="idempotency_key" type="hidden" value="([0-9a-f]+)"', page).group(1)
    payload = {"payee_id": roshan, "expense_ids": [str(e.id)], "paid_date": "2026-11-20", "bank_account_id": _bank_id(app),
               "payment_method": "UPI", "reference_no": "", "idempotency_key": key}
    admin.post("/expenses/payouts", data=payload)
    admin.post("/expenses/payouts", data=payload)                                  # double submit
    with app.app_context():
        assert db.session.get(Expense, e.id).claim_status == "reimbursed"
        r = db.session.scalars(select(Reimbursement).where(Reimbursement.idempotency_key == key)).one()
    t = _txns_for(app, r.id)
    assert len(t) == 1 and t[0].amount == Decimal("2400.00") and t[0].source_type == "reimbursement"
    summary = admin.get("/expenses/").data
    assert b"out-of-pocket" in summary


def test_reject_needs_reason_and_unclaimed_flow(app, admin):
    from app.models import Expense
    abdul = _uid(app, "Abdul")
    e = _expense(admin, app, paid_source="founder_personal", paid_by_user_id=abdul, bank_account_id="", submit_claim="")
    assert e.claim_status == "unclaimed"
    admin.post(f"/expenses/{e.id}", data={"action": "submit"})
    assert b"Give a reason" in admin.post(f"/expenses/{e.id}", data={"action": "reject", "rv-note": ""},
                                          follow_redirects=True).data
    admin.post(f"/expenses/{e.id}", data={"action": "reject", "rv-note": "Personal, not business"})
    with app.app_context():
        assert db.session.get(Expense, e.id).claim_status == "rejected"


def test_employee_claim_from_portal(app, outbox):
    from app.models import Expense
    a = app.test_client(); admin_login(app, a, "Eswar")
    emp = _approved_employee(app, a, outbox)
    me = app.test_client(); login(me, emp.email)
    form = me.get("/me/claims").data.decode()
    key = re.search(r'name="idempotency_key" type="hidden" value="([0-9a-f]+)"', form).group(1)
    res = me.post("/me/claims", data={"expense_date": "2026-11-18", "category_id": _category_id(app, "travel"),
                                      "description": "Bus to Paderu", "amount": "320", "engagement_id": "",
                                      "payment_method": "Cash", "notes": "", "idempotency_key": key})
    assert res.status_code == 302
    assert b"Bus to Paderu" in me.get("/me/claims").data
    with app.app_context():
        e = db.session.scalars(select(Expense).where(Expense.description == "Bus to Paderu")).one()
        assert (e.paid_source, e.claim_status) == ("employee_personal", "submitted")
    assert me.get("/expenses/").status_code == 403


# ------------------------------------------------------------------ bills

def test_bill_partial_payment_and_voucher_pdf(app, admin):
    from app.models import Bill, Vendor
    with app.app_context():
        v = Vendor(name=f"Travels {uuid.uuid4().hex[:6]}", normalized_name=uuid.uuid4().hex)
        db.session.add(v); db.session.commit(); vid = str(v.id)
    res = admin.post("/expenses/bills/new", data={"vendor_id": vid, "vendor_bill_no": f"SV/{uuid.uuid4().hex[:4]}",
                     "bill_date": "2026-11-14", "due_date": "2026-11-30", "category_id": _category_id(app, "travel"),
                     "engagement_id": "", "description": "Trainer travel", "amount_before_tax": "8400",
                     "tax_amount": "0", "tds_amount": "0", "notes": ""})
    assert res.status_code == 302
    bill_id = res.headers["Location"].rstrip("/").split("/")[-1]
    page = admin.get(f"/expenses/bills/{bill_id}").data.decode()
    key = re.search(r'name="p-idempotency_key" type="hidden" value="([0-9a-f]+)"', page).group(1)
    admin.post(f"/expenses/bills/{bill_id}", data={"p-amount": "5000", "p-expense_date": "2026-11-15",
               "p-paid_source": "company_account", "p-bank_account_id": _bank_id(app), "p-paid_by_user_id": "",
               "p-payment_method": "UPI", "p-reference_no": "", "p-description": "Bill payment",
               "p-category_id": _category_id(app, "travel"), "p-idempotency_key": key})
    with app.app_context():
        b = db.session.get(Bill, uuid.UUID(bill_id))
        assert b.status == "partially_paid" and b.bill_ref.startswith("FYNBL251128")
    assert b"more than the" in admin.post(f"/expenses/bills/{bill_id}", data={"p-amount": "9999", "p-expense_date": "2026-11-15",
               "p-paid_source": "company_account", "p-bank_account_id": _bank_id(app), "p-paid_by_user_id": "",
               "p-payment_method": "UPI", "p-reference_no": "", "p-description": "Bill payment",
               "p-category_id": _category_id(app, "travel"), "p-idempotency_key": uuid.uuid4().hex}, follow_redirects=True).data
    pdf = admin.get(f"/expenses/bills/{bill_id}/pdf")
    assert pdf.mimetype == "application/pdf" and pdf.data.startswith(b"%PDF")


# ------------------------------------------------------------------ payroll

def test_salary_payslip_publish_pay_and_immutability(app, outbox):
    from app.models import Payslip, PayrollRun
    a = app.test_client(); admin_login(app, a, "Abdul")
    emp = _approved_employee(app, a, outbox)
    assert a.post(f"/payroll/structures/{emp.id}", data={"c-SALARY": "15000", "c-TDS": "0",
                                                         "effective_from": "2026-08-01", "reason": "Joining"}).status_code == 302
    a.post("/payroll/generate", data={"month": "2026-09"})
    with app.app_context():
        p = db.session.scalars(select(Payslip).where(Payslip.employee_id == emp.id)).one()
        assert (p.status, p.gross_earnings, p.net_pay) == ("draft", Decimal("15000.00"), Decimal("15000.00"))
        pid = p.id
    a.post(f"/payroll/payslips/{pid}", data={"action": "save", "c-SALARY": "15000", "c-INCENTIVE": "1000", "c-TDS": "500",
                                             "paid_days": "30", "lop_days": "0"})
    a.post(f"/payroll/payslips/{pid}", data={"action": "publish", "payment_date": "2026-09-18"})
    with app.app_context():
        p = db.session.get(Payslip, pid)
        assert p.status == "published" and p.payslip_no.startswith("FYNPS251128") and p.net_pay == Decimal("15500.00")
        assert p.employee_snapshot["bank_account_display"] == "XXXXXX7180"
    # salary revision later does not change the issued payslip
    a.post(f"/payroll/structures/{emp.id}", data={"c-SALARY": "20000", "effective_from": "2026-10-01", "reason": "Revision"})
    assert b"can&#39;t be changed" in a.post(f"/payroll/payslips/{pid}", data={"action": "save", "c-SALARY": "1"},
                                             follow_redirects=True).data
    # employee sees it (and the notification has no amount)
    me = app.test_client(); login(me, emp.email)
    assert p.payslip_no.encode() in me.get("/me/payslips").data
    assert me.get(f"/me/payslips/{pid}/pdf").data.startswith(b"%PDF")
    assert "15" not in outbox[-1]["body"].split("Open the portal")[0].replace("2026", "")
    # mark paid → salary debit once
    a.post(f"/payroll/payslips/{pid}", data={"action": "pay", "paid_on": "2026-09-18", "bank_account_id": _bank_id(app),
                                             "payment_method": "Bank Transfer (NEFT/RTGS/IMPS)", "reference_no": "UTR1"})
    t = _txns_for(app, pid)
    assert len(t) == 1 and t[0].amount == Decimal("15500.00") and t[0].source_type == "payslip"
    assert b"can&#39;t be voided" in a.post(f"/payroll/payslips/{pid}", data={"action": "void", "reason": "x"},
                                            follow_redirects=True).data


def test_other_employee_cannot_open_my_payslip(app, outbox):
    from app.models import Payslip
    a = app.test_client(); admin_login(app, a, "Abdul")
    e1, e2 = _approved_employee(app, a, outbox), _approved_employee(app, a, outbox)
    a.post(f"/payroll/structures/{e1.id}", data={"c-SALARY": "12000", "effective_from": "2026-08-01", "reason": ""})
    a.post("/payroll/generate", data={"month": "2026-10"})
    with app.app_context():
        pid = db.session.scalars(select(Payslip.id).where(Payslip.employee_id == e1.id)).first()
    a.post(f"/payroll/payslips/{pid}", data={"action": "publish", "payment_date": ""})
    other = app.test_client(); login(other, e2.email)
    assert other.get(f"/me/payslips/{pid}/pdf").status_code == 404
    assert other.get(f"/payroll/payslips/{pid}").status_code == 403
