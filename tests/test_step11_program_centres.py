"""Programs with several centres (e.g. Aarohan AI fellowship: 1 campus, then 2 more after 2 months)."""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.extensions import db
from tests.test_step4_engagements import add_phase, make_engagement, receive
from tests.test_step6_people import register
from tests.test_step9_changes import _approve, admin  # noqa: F401  (fixture)

CENTRE = dict(branch="", academic_year="", trainer_id="", delivery_mode="offline", status="active", description="",
              per_student_cost="", student_count="30")


def _centre(app, admin, eng, title, budget, start, end="2026-11-30"):
    from app.models import WorkshopSection
    res = admin.post(f"/programs/{eng.id}/sections/new", data={**CENTRE, "title": title, "location": f"{title} campus",
                                                                "budget": budget, "start_date": start, "end_date": end})
    assert res.status_code == 302, res.data[:1500]
    with app.app_context():
        return db.session.scalars(select(WorkshopSection.id).where(WorkshopSection.engagement_id == eng.id,
                                                                   WorkshopSection.title == title)).one()


def _cat(app, code):
    from app.models import BankAccount, FinanceCategory
    with app.app_context():
        return (str(db.session.scalars(select(FinanceCategory.id).where(FinanceCategory.code == code)).one()),
                str(db.session.scalars(select(BankAccount.id)).first()))


def _expense(admin, cat, bank, eng, section, amount, desc, payee=""):
    return admin.post("/expenses/new", data={
        "expense_date": "2026-11-10", "description": desc, "amount": amount, "category_id": cat,
        "engagement_id": str(eng.id), "section_id": str(section) if section else "", "payee_employee_id": payee,
        "paid_source": "company_account", "bank_account_id": bank, "paid_by_user_id": "", "payment_method": "",
        "reference_no": "", "notes": "", "submit_claim": "y", "idempotency_key": uuid.uuid4().hex})


def test_program_with_three_centres_money_per_centre(app, admin, outbox):
    from app.models import Payslip
    from app.services import centres
    eng = make_engagement(app, admin, "program", contract="3500000", start_date="2026-06-01", end_date="2026-11-30")
    chintapalli = _centre(app, admin, eng, "YTC Chintapalli", "1100000", "2026-06-01")
    pedhabayalu = _centre(app, admin, eng, "YTC Pedhabayalu (Boys)", "1200000", "2026-08-01")
    araku = _centre(app, admin, eng, "Araku Valley (Girls)", "1200000", "2026-08-01")

    # client money for Chintapalli
    assert admin.post(f"/programs/{eng.id}/phases", data={"ph-name": "Chintapalli advance", "ph-expected_amount": "330000",
                                                          "ph-expected_date": "", "ph-notes": "",
                                                          "ph-section_id": str(chintapalli)}).status_code == 302
    from app.models import PaymentPhase
    with app.app_context():
        phase = db.session.scalars(select(PaymentPhase).where(PaymentPhase.engagement_id == eng.id)).one()
        assert phase.section_id == chintapalli
    assert receive(app, admin, eng, phase.id, "330000", key=uuid.uuid4().hex).status_code == 302

    # trainer on Chintapalli on ₹15,000 a month, one paid payslip
    _, email, app_id = register(app, admin, outbox, token="signup")
    trainer = _approve(app, admin, outbox, app_id, start="2026-06-01", end="2026-11-30")
    admin.post(f"/payroll/structures/{trainer.id}", data={"effective_from": "2026-06-01", "reason": "Joining",
                                                          "c-SALARY": "15000"})
    assert admin.post(f"/programs/{eng.id}/team", data={"m-employee_id": str(trainer.id), "m-role": "trainer",
                                                        "m-section_id": str(chintapalli), "m-responsibilities": "",
                                                        "m-agreed_fee": ""}).status_code == 302
    with app.app_context():
        db.session.add(Payslip(payslip_no=f"PS-T-{uuid.uuid4().hex[:8]}", employee_id=trainer.id, period_start=date(2026, 8, 1), period_end=date(2026, 8, 31),
                               employee_snapshot={}, gross_earnings=Decimal("15000"), total_deductions=Decimal("0"),
                               net_pay=Decimal("15000"), status="paid", payment_date=date(2026, 9, 1)))
        db.session.commit()

    prog, bank = _cat(app, "program_expense")
    office, _ = _cat(app, "office")
    tpay, _ = _cat(app, "trainer_payment")
    assert _expense(admin, prog, bank, eng, pedhabayalu, "10000", "Lab setup").status_code == 302
    assert _expense(admin, office, bank, eng, araku, "2500", "Stationery").status_code == 302
    assert _expense(admin, tpay, bank, eng, chintapalli, "6100", "Travel allowance", payee=str(trainer.id)).status_code == 302
    assert _expense(admin, prog, bank, eng, None, "1000", "Shared banner").status_code == 302
    # a centre from another program is refused
    other = make_engagement(app, admin, "program")
    stray = _centre(app, admin, other, "Elsewhere", "1000", "2026-06-01")
    page = admin.post("/expenses/new", data={"expense_date": "2026-11-10", "description": "Wrong centre", "amount": "50",
                                             "category_id": prog, "engagement_id": str(eng.id), "section_id": str(stray),
                                             "payee_employee_id": "", "paid_source": "company_account",
                                             "bank_account_id": bank, "paid_by_user_id": "", "payment_method": "",
                                             "reference_no": "", "notes": "", "submit_claim": "y",
                                             "idempotency_key": uuid.uuid4().hex}, follow_redirects=True).data
    assert b"belong to the chosen program" in page

    with app.app_context():
        from app.models import Engagement
        m = centres.summary(db.session.get(Engagement, eng.id))
    rows = {r["title"]: r for r in m["rows"]}
    c = rows["YTC Chintapalli"]
    assert (c["budget"], c["received"], c["pending"]) == (Decimal("1100000"), Decimal("330000"), Decimal("770000"))
    assert c["salary"] == Decimal("15000") and c["trainer"] == Decimal("6100") and c["paid"] == Decimal("21100")
    assert c["profit"] == Decimal("1078900") and c["planned_salary"] == Decimal("90000")
    assert rows["YTC Pedhabayalu (Boys)"]["other"] == Decimal("10000")
    assert rows["Araku Valley (Girls)"]["fynity"] == Decimal("2500")
    assert rows["Whole program (not linked to a centre)"]["other"] == Decimal("1000")
    assert m["total"]["budget"] == Decimal("3500000") and m["total"]["paid"] == Decimal("34600")
    t = m["tracker"][0]
    assert (t["centre"], t["salary"], t["paid_to"], t["planned"], t["variance"]) == (
        "YTC Chintapalli", Decimal("15000"), Decimal("6100"), Decimal("90000"), Decimal("75000"))

    page = admin.get(f"/programs/{eng.id}?tab=sections").data.decode()
    for text_ in ("Centre-wise financial summary", "YTC Pedhabayalu (Boys)", "Araku Valley (Girls)",
                  "Individual trainer cost tracker", "Pending payments", "not linked to a centre", "7,70,000"):
        assert text_ in page, text_
    assert ">Centres<" in admin.get(f"/programs/{eng.id}").data.decode()
    pay = admin.get(f"/programs/{eng.id}?tab=payments").data.decode()
    assert "YTC Chintapalli" in pay and 'name="ph-section_id"' in pay
    form = admin.get(f"/expenses/new?engagement_id={eng.id}").data.decode()
    assert f'data-eng="{eng.id}"' in form and 'data-filter-attr="eng"' in form


def test_single_centre_program_and_centre_form(app, admin):
    eng = make_engagement(app, admin, "program", contract="500000")
    page = admin.get(f"/programs/{eng.id}?tab=sections").data.decode()
    assert "Runs as a single centre" in page and "5,00,000" in page
    form = admin.get(f"/programs/{eng.id}/sections/new").data.decode()
    assert "Location / campus address" in form and "Fee per student" not in form
    assert admin.get(f"/events/{make_engagement(app, admin, 'event').id}/sections/new").status_code == 404
    # workshops keep their sections tab
    ws = make_engagement(app, admin, "workshop")
    assert b"Workshop sections" in admin.get(f"/workshops/{ws.id}?tab=sections").data


def test_section_trainer_is_on_team_and_overview_shows_profit(app, admin, outbox):
    from app.models import Engagement, EngagementMember
    from app.services import centres
    eng = make_engagement(app, admin, "workshop", contract="0", start_date="2026-11-01", end_date="2026-11-30")
    trainers = []
    for _ in range(2):
        _, _, app_id = register(app, admin, outbox, token="signup")
        trainers.append(_approve(app, admin, outbox, app_id))
    a, b = trainers
    base = dict(branch="CSE", academic_year="III Year", delivery_mode="offline", status="active", description="",
                per_student_cost="200", student_count="50", budget="", location="", start_date="2026-11-01",
                end_date="2026-11-30")
    assert admin.post(f"/workshops/{eng.id}/sections/new",
                      data={**base, "title": "Python", "trainer_id": str(a.id), "trainer_fee": "4000"}).status_code == 302
    with app.app_context():
        m = db.session.scalars(select(EngagementMember).where(EngagementMember.engagement_id == eng.id)).one()
        assert (m.employee_id, m.role, m.agreed_fee) == (a.id, "trainer", Decimal("4000.00")) and m.section_id
        sid = m.section_id
    admin.post(f"/workshops/{eng.id}/sections/sync-contract")
    # client pays half, trainer paid in full
    admin.post(f"/workshops/{eng.id}/phases", data={"ph-name": "Advance", "ph-expected_amount": "5000",
                                                   "ph-expected_date": "", "ph-notes": "", "ph-section_id": str(sid)})
    from app.models import PaymentPhase
    with app.app_context():
        ph = db.session.scalars(select(PaymentPhase.id).where(PaymentPhase.engagement_id == eng.id)).one()
    receive(app, admin, eng, ph, "5000", key=uuid.uuid4().hex)

    page = admin.get(f"/workshops/{eng.id}").data.decode()
    for text_ in ("Budget, costs &amp; profit", "Expected profit", "Actual profit", "Partly received",
                  "Trainers &amp; their pay", a.full_name):
        assert text_ in page, text_
    with app.app_context():
        mny = centres.summary(db.session.get(Engagement, eng.id))
    t = mny["total"]
    assert (t["budget"], t["fees_due"], t["expected_profit"], t["actual_profit"]) == (
        Decimal("10000"), Decimal("4000"), Decimal("6000"), Decimal("5000"))

    tpay, bank = _cat(app, "trainer_payment")
    assert _expense(admin, tpay, bank, eng, sid, "4000", "Trainer fee", payee=str(a.id)).status_code == 302
    with app.app_context():
        t = centres.summary(db.session.get(Engagement, eng.id))["total"]
    assert (t["fees_due"], t["expected_profit"], t["actual_profit"], t["settled"]) == (
        Decimal("0"), Decimal("6000"), Decimal("1000"), False)

    # swap the trainer after the section started: the first trainer's assignment is closed, not deleted
    edit = {**base, "title": "Python", "trainer_id": str(b.id), "trainer_fee": "3000", "budget": "10000"}
    assert admin.post(f"/workshops/{eng.id}/sections/{sid}", data=edit).status_code == 302
    with app.app_context():
        rows = {m.employee_id: m for m in db.session.scalars(select(EngagementMember).where(
            EngagementMember.engagement_id == eng.id, EngagementMember.removed_at.is_(None)))}
        assert rows[a.id].assigned_to is not None and rows[b.id].agreed_fee == Decimal("3000.00")
    form = admin.get(f"/workshops/{eng.id}/sections/{sid}").data.decode()
    assert 'value="3000.00"' in form


def test_program_overview_lists_centres_with_received_status(app, admin):
    eng = make_engagement(app, admin, "program", contract="2300000", start_date="2026-06-01", end_date="2026-11-30")
    _centre(app, admin, eng, "YTC Chintapalli", "1100000", "2026-06-01")
    _centre(app, admin, eng, "Araku Valley (Girls)", "1200000", "2026-08-01")
    page = admin.get(f"/programs/{eng.id}").data.decode()
    assert page.count("Not received") >= 2 and "Full centres breakdown" in page and "23,00,000" in page
