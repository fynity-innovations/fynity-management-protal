"""Admin profile fields, quick (no-login) trainer records with payment, and the engagement Profit tab."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from app.extensions import db
from tests.test_step4_engagements import _bank_id, make_engagement
from tests.test_step9_changes import admin  # noqa: F401  (fixture)


def test_admin_profile_fields(app, admin):
    from app.models import User
    res = admin.post("/account/profile", data={"full_name": "Roshan", "designation": "Co-founder & CEO",
                                              "linkedin_url": "linkedin.com/in/roshan", "github_url": "", "phone": "",
                                              "bio": "Builds things."})
    assert res.status_code == 302
    page = admin.get("/account/").data.decode()
    assert "Co-founder &amp; CEO" in page and "https://linkedin.com/in/roshan" in page
    with app.app_context():
        u = db.session.scalars(select(User).where(User.full_name == "Roshan")).one()
        assert u.designation == "Co-founder & CEO"
    assert "Co-founder &amp; CEO" in admin.get("/dashboard/").data.decode()          # shown in the top bar


def test_quick_trainer_with_payment_shows_in_profit(app, admin):
    from app.models import Employee, EngagementMember, Expense
    eng = make_engagement(app, admin, "workshop", start_date="2026-09-01", end_date="2026-09-05")
    res = admin.post("/employees/quick-trainer", data={
        "full_name": "Guest Trainer", "email": "", "phone": "9876501234", "designation": "Trainer", "notes": "",
        "employee_type": "trainer", "engagement_id": str(eng.id), "section_id": "", "start_date": "2026-09-01",
        "end_date": "2026-09-05", "agreed_fee": "8000", "amount_paid": "8000", "paid_on": "2026-09-06",
        "bank_account_id": _bank_id(app), "payment_method": "", "reference_no": "UPI123", "past": "y"})
    assert res.status_code == 302, res.data[:400]
    with app.app_context():
        emp = db.session.scalars(select(Employee).where(Employee.full_name == "Guest Trainer")).one()
        assert emp.user_id is None and emp.status == "inactive" and emp.email.endswith("fynity.invalid")
        m = db.session.scalars(select(EngagementMember).where(EngagementMember.employee_id == emp.id)).one()
        assert m.agreed_fee == Decimal("8000.00")
        x = db.session.scalars(select(Expense).where(Expense.payee_employee_id == emp.id)).one()
        assert x.amount == Decimal("8000.00") and x.engagement_id == eng.id
    profit = admin.get(f"/workshops/{eng.id}?tab=profit").data.decode()
    assert "Costs counted in the profit" in profit and "Guest Trainer" in profit and "Expected profit" in profit
    listing = admin.get("/employees/?status=all").data.decode()
    assert "Guest Trainer" in listing and "fynity.invalid" not in listing
