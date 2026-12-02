"""Step 1 acceptance tests: schema, seed, numbering, encryption, and the database-level money rules."""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.conftest import category

# ------------------------------------------------------------------ schema & seed


def test_all_tables_and_views_exist(session):
    tables = session.scalar(text("""SELECT count(*) FROM information_schema.tables
                                    WHERE table_schema='public' AND table_type='BASE TABLE'
                                    AND table_name <> 'alembic_version'"""))
    views = session.scalar(text("SELECT count(*) FROM information_schema.views WHERE table_schema='public'"))
    assert (tables, views) == (86, 5)


def test_three_equal_admins_no_super_admin(session):
    from app.models import User
    admins = session.scalars(select(User).where(User.role == "admin")).all()
    assert sorted(a.full_name for a in admins) == ["Abdul", "Eswar", "Roshan"]
    assert {a.role for a in admins} == {"admin"}            # one role, no hidden super-admin


def test_company_and_bank_seeded_with_encrypted_account(session, bank):
    from app.models import CompanySettings
    from app.security.crypto import decrypt, mask_account
    company = session.get(CompanySettings, 1)
    assert company.legal_name == "Fynity Innovations LLP" and company.pan == "AAKFF9544Q"
    assert b"50200117555070" not in bytes(bank.account_no_enc)          # stored encrypted
    assert decrypt(bank.account_no_enc) == "50200117555070"
    assert mask_account(bank.account_last4) == "XXXXXX5070"


def test_seed_is_idempotent(app):
    from app.cli import run_seed
    from tests.conftest import TEST_ADMINS
    with app.app_context():
        counts = run_seed(TEST_ADMINS)
    assert all(n == 0 for n in counts.values()), counts


# ------------------------------------------------------------------ numbering


def test_invoice_numbers_continue_after_existing_ones(session):
    from app.services.numbering import next_number
    assert next_number("INV_WORKSHOP") == "FYNWS251128003"     # FYNWS251128002 already issued
    assert next_number("INV_WORKSHOP") == "FYNWS251128004"
    assert next_number("INV_PROGRAM") == "FYNCL25112802"       # FYNCL25112801 already issued
    assert next_number("INV_PROJECT") == "FYNPR25112801"
    assert next_number("INV_EVENT") == "FYNET25112801"
    assert next_number("EMPLOYEE") == "FYN112801"              # employee IDs start at FYN112801


def test_rolled_back_number_is_not_burnt(session):
    from app.services.numbering import next_number
    first = next_number("INV_PROJECT")
    session.rollback()
    assert next_number("INV_PROJECT") == first


def test_serial_grows_past_width_and_never_goes_back(session):
    from app.services.numbering import ensure_at_least, next_number, parse_serial
    ensure_at_least("INV_EVENT", 99)
    assert next_number("INV_EVENT") == "FYNET251128100"
    ensure_at_least("INV_EVENT", 5)                             # lower value is ignored
    assert next_number("INV_EVENT") == "FYNET251128101"
    assert parse_serial("INV_WORKSHOP", "FYNWS251128002") == 2


# ------------------------------------------------------------------ audit log


def test_activity_log_is_append_only(session):
    from app.models import ActivityLog
    log = ActivityLog(module="test", entity_type="engagement", action="create")
    session.add(log)
    session.flush()
    with pytest.raises(DBAPIError, match="append-only"):
        with session.begin_nested():
            session.execute(text("UPDATE activity_logs SET action='tampered' WHERE id=:id"), {"id": log.id})
    with pytest.raises(DBAPIError, match="append-only"):
        with session.begin_nested():
            session.execute(text("DELETE FROM activity_logs WHERE id=:id"), {"id": log.id})


# ------------------------------------------------------------------ ledger


def _txn(session, bank, **kw):
    from app.models import Transaction
    t = Transaction(txn_no=f"T-{uuid.uuid4().hex[:8]}", txn_date=date(2026, 11, 21), direction="credit",
                    amount=Decimal("20000"), bank_account_id=bank.id,
                    category_id=category(session, "workshop_payment").id, description="test", **kw)
    session.add(t)
    session.flush()
    return t


def test_ledger_amount_is_immutable_and_undeletable(session, bank):
    t = _txn(session, bank, source_type="manual")
    with pytest.raises(DBAPIError, match="immutable"):
        with session.begin_nested():
            session.execute(text("UPDATE transactions SET amount = 1 WHERE id=:id"), {"id": t.id})
    with pytest.raises(DBAPIError, match="append-only"):
        with session.begin_nested():
            session.execute(text("DELETE FROM transactions WHERE id=:id"), {"id": t.id})


def test_same_source_cannot_be_posted_twice(session, bank):
    source = uuid.uuid4()
    _txn(session, bank, source_type="receipt", source_id=source)
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            _txn(session, bank, source_type="receipt", source_id=source)


# ------------------------------------------------------------------ partial payment (PRD §5.4)


def test_partial_payment_leaves_balance_pending(session, engagement, bank):
    from app.models import PaymentPhase, Receipt, ReceiptAllocation
    phase = PaymentPhase(engagement_id=engagement.id, seq=1, name="Phase 1", expected_amount=Decimal("30000"))
    session.add(phase)
    session.flush()
    r = Receipt(receipt_no=f"R-{uuid.uuid4().hex[:6]}", engagement_id=engagement.id, received_date=date(2026, 11, 21),
                amount=Decimal("20000"), bank_account_id=bank.id, payment_method="UPI",
                idempotency_key=uuid.uuid4().hex)
    session.add(r)
    session.flush()
    session.add(ReceiptAllocation(receipt_id=r.id, payment_phase_id=phase.id, amount=Decimal("20000")))
    session.flush()

    row = session.execute(text("SELECT amount_received, balance, payment_status FROM v_payment_phase_status "
                               "WHERE id = :id"), {"id": phase.id}).one()
    assert row == (Decimal("20000.00"), Decimal("10000.00"), "partial")

    fin = session.execute(text("SELECT contract_value, cash_received, pending FROM v_engagement_financials "
                               "WHERE engagement_id = :id"), {"id": engagement.id}).one()
    assert fin == (Decimal("30000.00"), Decimal("20000.00"), Decimal("10000.00"))


# ------------------------------------------------------------------ expenses (PRD §9.3)


def test_company_paid_expense_cannot_be_claimed(session, bank, admin):
    from app.models import Expense
    with pytest.raises(IntegrityError, match="paid_source_rules"):
        with session.begin_nested():
            session.add(Expense(expense_no="E-1", expense_date=date(2026, 11, 21),
                                category_id=category(session, "travel").id, description="Bus",
                                amount=Decimal("500"), paid_source="company_account", bank_account_id=bank.id,
                                claim_status="submitted"))
            session.flush()


def test_personal_expense_needs_payer(session):
    from app.models import Expense
    with pytest.raises(IntegrityError, match="paid_source_rules"):
        with session.begin_nested():
            session.add(Expense(expense_no="E-2", expense_date=date(2026, 11, 21),
                                category_id=category(session, "travel").id, description="Bus",
                                amount=Decimal("500"), paid_source="founder_personal", claim_status="unclaimed"))
            session.flush()


# ------------------------------------------------------------------ payslips & invoices


def test_published_payslip_is_immutable(session):
    from app.models import Employee, Payslip
    emp = Employee(employee_code=f"T{uuid.uuid4().hex[:6]}", full_name="Test Employee",
                   email=f"{uuid.uuid4().hex[:6]}@example.com", employee_type="employee")
    session.add(emp)
    session.flush()
    p = Payslip(payslip_no=f"PS-{uuid.uuid4().hex[:6]}", employee_id=emp.id, period_start=date(2026, 9, 1),
                period_end=date(2026, 9, 30), employee_snapshot={"name": "Test Employee"},
                gross_earnings=Decimal("15000"), total_deductions=Decimal("0"), net_pay=Decimal("15000"),
                status="published")
    session.add(p)
    session.flush()
    with pytest.raises(DBAPIError, match="immutable"):
        with session.begin_nested():
            session.execute(text("UPDATE payslips SET net_pay = 16000, gross_earnings = 16000 WHERE id=:id"),
                            {"id": p.id})
    # status changes (e.g. marking paid) are still allowed
    session.execute(text("UPDATE payslips SET status = 'paid' WHERE id=:id"), {"id": p.id})


def test_issued_invoice_must_have_number(session, engagement):
    from app.models import Invoice
    with pytest.raises(IntegrityError, match="issued_has_number"):
        with session.begin_nested():
            session.add(Invoice(series_code="INV_WORKSHOP", layout="workshop", engagement_id=engagement.id,
                                client_id=engagement.client_id, invoice_date=date(2026, 11, 21),
                                bill_to_name="Eswar College", status="issued"))
            session.flush()


# ------------------------------------------------------------------ app


def test_home_requires_sign_in(client):
    res = client.get("/")
    assert res.status_code == 302 and "/login" in res.headers["Location"]


def test_healthz(client):
    res = client.get("/healthz")
    assert res.status_code == 200 and res.get_json() == {"status": "ok", "database": "ok"}


def test_rupee_helpers():
    from app.utils.money import amount_in_words, format_inr
    assert format_inr(1100000, 0) == "11,00,000"
    assert amount_in_words(330000) == "Rupees Three Lakh Thirty Thousand Only"
