"""Change request (Nov 2026): sign-up, approval terms, employee IDs, DP, working days, expenses, section invoices,
archive, filters, calendar meetings, logo, training removed."""
from __future__ import annotations

import io
import re
import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app.extensions import db
from tests.conftest import PASSWORD, admin_login, login
from tests.test_step3_settings_clients import PNG
from tests.test_step4_engagements import make_engagement
from tests.test_step6_people import _otp, full_application, register, with_files


@pytest.fixture()
def admin(app):
    c = app.test_client()
    admin_login(app, c, "Roshan")
    return c


def _approve(app, admin, outbox, app_id, role="trainer", start="2026-08-01", end="2027-01-31"):
    from app.models import Employee, EmployeeApplication
    res = admin.post(f"/employees/applications/{app_id}", data={
        "action": "approve", "ap-employee_type": role, "ap-designation": "Trainer", "ap-department": "",
        "ap-employment_type": "contract", "ap-joining_date": start, "ap-expected_end_date": end,
        "ap-work_location": "Narasaraopet", "ap-create_login": "y"})
    assert res.status_code == 302, res.data[:800]
    with app.app_context():
        emp = db.session.get(Employee, db.session.get(EmployeeApplication, app_id).employee_id)
        db.session.expunge(emp)
    link = re.search(r"https?://\S+", outbox[-1]["body"]).group(0).split("portal.test", 1)[-1]
    app.test_client().post(link, data={"password": PASSWORD, "confirm": PASSWORD})
    return emp


# ------------------------------------------------------------------ 1-2: login page, sign-up, registration

def test_login_page_has_no_signup_and_original_logo(client):
    page = client.get("/login").data
    assert b"/join/" not in page and b"Sign up" not in page and b"fynity-logo" in page
    assert client.get("/join/").status_code == 404 and client.get("/join/signup").status_code == 410
    assert b"Forgot" in page
    assert client.get("/training/").status_code in (302, 404)          # Training module removed


def test_public_signup_without_invite_and_admin_assigns_role(app, admin, outbox):
    from app.models import Employee, User
    _, email, app_id = register(app, admin, outbox, token="signup")
    emp = _approve(app, admin, outbox, app_id, role="trainer", start="2026-08-01", end="2027-01-31")
    assert emp.employee_type == "trainer" and emp.expected_end_date == date(2027, 1, 31)
    assert re.fullmatch(r"FYN1128\d{2,}", emp.employee_code)
    assert emp.previous_role == "Python Trainer"
    assert emp.permanent_address == emp.current_address                 # "same as current address" box
    assert emp.photo_file_id is not None                                # registration photo became the DP
    me = app.test_client()
    login(me, email)
    assert me.get("/files/photo/me").status_code == 200
    with app.app_context():
        other = db.session.scalars(select(Employee).where(Employee.id != emp.id, Employee.photo_file_id.is_not(None))).first()
    if other:
        assert me.get(f"/files/photo/employee/{other.id}").status_code == 403


def test_employee_ids_are_sequential_and_unique(app, admin, outbox):
    codes = []
    for _ in range(2):
        _, _, app_id = register(app, admin, outbox, token="signup")
        codes.append(_approve(app, admin, outbox, app_id).employee_code)
    a, b = (int(c[len("FYN1128"):]) for c in codes)
    assert b > a and codes[0] != codes[1]


def test_admin_can_add_full_details_and_edit(app, admin, outbox):
    from app.models import Employee, EmployeeBankAccount
    from app.security.crypto import decrypt
    email = f"direct.{uuid.uuid4().hex[:6]}@example.com"
    data = full_application(email, employee_type="trainer", designation="Trainer", department="",
                            employment_type="contract", work_location="Guntur", joining_date="2026-09-01",
                            expected_end_date="2026-09-03", create_login="")
    data.pop("declaration"); data.pop("submit_application")
    data["email"] = email
    res = admin.post("/employees/new", data=with_files(data), content_type="multipart/form-data")
    assert res.status_code == 302, res.data[:1500]
    with app.app_context():
        emp = db.session.scalars(select(Employee).where(Employee.email == email)).one()
        assert emp.photo_file_id and emp.expected_end_date == date(2026, 9, 3)
        acct = db.session.scalars(select(EmployeeBankAccount).where(EmployeeBankAccount.employee_id == emp.id)).one()
        assert decrypt(acct.account_no_enc) == "5505157180"
    page = admin.get(f"/employees/{emp.id}").data
    assert b"3 days" in page                                            # training duration shown
    edit = full_application(email, full_name="Pathan T Khan", account_no="", account_no_confirm="", aadhaar="", pan="")
    assert admin.post(f"/employees/{emp.id}/edit", data=edit).status_code == 302
    with app.app_context():
        e2 = db.session.get(Employee, emp.id)
        assert e2.full_name == "Pathan T Khan"
        assert db.session.scalars(select(EmployeeBankAccount).where(EmployeeBankAccount.employee_id == emp.id,
                                                                    EmployeeBankAccount.deleted_at.is_(None))).one()


# ------------------------------------------------------------------ 3: archive, filters, calendar

def test_employee_archive_and_filter(app, admin, outbox):
    _, _, app_id = register(app, admin, outbox, token="signup")
    emp = _approve(app, admin, outbox, app_id)
    assert admin.post(f"/employees/{emp.id}/archive").status_code == 302
    row = f'href="/employees/{emp.id}"'.encode()
    assert row not in admin.get("/employees/?q=" + emp.employee_code).data
    assert row in admin.get("/employees/?show=archived&q=" + emp.employee_code).data
    admin.post(f"/employees/{emp.id}/archive")
    assert row in admin.get("/employees/?q=" + emp.employee_code).data


def test_bad_filter_values_never_crash(admin):
    for url in ("/transactions/?bank=x&category=y&source=z&linked=q", "/expenses/?category=x&group=y&source=z",
                "/tasks/?who=x&engagement=y&priority=z&show=w", "/workshops/?client=x&category=y&show=all",
                "/vendors?show=all", "/attendance/approvals?emp=x", "/attendance/?type=trainer&q=a"):
        assert admin.get(url).status_code == 200, url


def test_meeting_from_workshop_and_client_shows_on_calendar(app, admin):
    eng = make_engagement(app, admin, "workshop")
    when = (date.today() + timedelta(days=3)).isoformat() + "T10:30"
    res = admin.post("/calendar/schedule", data={"title": "Review with TPO", "starts_at": when,
                                                 "engagement_id": str(eng.id), "next": f"/workshops/{eng.id}"})
    assert res.status_code == 302 and res.headers["Location"].endswith(f"/workshops/{eng.id}")
    month = when[:7]
    assert b"Review with TPO" in admin.get(f"/calendar/?month={month}").data
    assert b"Review with TPO" in admin.get(f"/workshops/{eng.id}").data
    assert b"Review with TPO" in admin.get(f"/clients/{eng.client_id}").data          # same client
    assert b"Review with TPO" in admin.get("/dashboard/").data                        # next-30-days agenda


# ------------------------------------------------------------------ 5: expenses

def test_project_expense_needs_matching_engagement(app, admin):
    from app.models import BankAccount, Expense, FinanceCategory
    eng = make_engagement(app, admin, "workshop")
    with app.app_context():
        ws_cat = db.session.scalars(select(FinanceCategory).where(FinanceCategory.code == "workshop_expense")).one().id
        pr_cat = db.session.scalars(select(FinanceCategory).where(FinanceCategory.code == "project_expense")).one().id
        gift = db.session.scalars(select(FinanceCategory).where(FinanceCategory.code == "employee_gifts")).one().id
        bank = db.session.scalars(select(BankAccount)).first().id
    base = {"expense_date": date.today().isoformat(), "description": "Trainer stay", "amount": "1500",
            "paid_source": "company_account", "bank_account_id": str(bank), "paid_by_user_id": "", "payment_method": "",
            "reference_no": "", "notes": "", "submit_claim": "y"}
    r = admin.post("/expenses/new", data={**base, "category_id": str(ws_cat), "engagement_id": "",
                                          "idempotency_key": uuid.uuid4().hex}, follow_redirects=True)
    assert b"choose which workshop" in r.data
    r = admin.post("/expenses/new", data={**base, "category_id": str(pr_cat), "engagement_id": str(eng.id),
                                          "idempotency_key": uuid.uuid4().hex}, follow_redirects=True)
    assert b"is a workshop" in r.data
    assert admin.post("/expenses/new", data={**base, "category_id": str(ws_cat), "engagement_id": str(eng.id),
                                             "idempotency_key": uuid.uuid4().hex}).status_code == 302
    assert admin.post("/expenses/new", data={**base, "category_id": str(gift), "engagement_id": "",
                                             "description": "Diwali gifts",
                                             "idempotency_key": uuid.uuid4().hex}).status_code == 302
    page = admin.get("/expenses/?group=exp_business").data
    assert b"Diwali gifts" in page and b"Trainer stay" not in page
    assert b"Workshops" in admin.get("/dashboard/").data


# ------------------------------------------------------------------ 8: section-wise invoices

def test_section_invoices_and_overall_invoice(app, admin):
    from app.models import BankAccount, Invoice, TaxRate, WorkshopSection
    eng = make_engagement(app, admin, "workshop", contract="0")
    with app.app_context():
        tax = str(db.session.scalars(select(TaxRate).where(TaxRate.is_exempt.is_(True))).first().id)
        bank = str(db.session.scalars(select(BankAccount)).first().id)
    for t, n in (("Section A", "40"), ("Section B", "30")):
        admin.post(f"/workshops/{eng.id}/sections/new", data={"title": t, "description": "", "branch": "", "academic_year": "",
                   "student_count": n, "trainer_id": "", "start_date": "", "end_date": "", "budget": "",
                   "per_student_cost": "200", "delivery_mode": "", "status": "upcoming", "skills": ""})
    with app.app_context():
        secs = db.session.scalars(select(WorkshopSection).where(WorkshopSection.engagement_id == eng.id)
                                  .order_by(WorkshopSection.title)).all()
        assert len(secs) == 2
    form = admin.get(f"/invoices/new?engagement_id={eng.id}&section_id={secs[0].id}")
    assert b"Section-wise invoice" in form.data
    csrf_free = {"layout": "workshop", "invoice_date": "2026-11-20", "due_date": "2026-12-05", "fee_per_student": "200",
                 "client_id": str(eng.client_id), "bill_to_name": "Test College", "bill_to_attention": "", "bill_to_contact": "",
                 "bill_to_address": "Somewhere", "bill_to_email": "", "bill_to_phone": "", "bill_to_gstin": "",
                 "bill_to_state_code": "37", "place_of_supply": "37", "reference_no": "", "notes": "", "terms": "",
                 "tax_rate_id": tax, "discount": "0", "bank_account_id": bank, "domain": "", "instalment_label": ""}
    r = admin.post(f"/invoices/new?engagement_id={eng.id}&section_id={secs[0].id}", data=csrf_free)
    assert r.status_code == 302, r.data[:1500]
    again = admin.post(f"/invoices/new?engagement_id={eng.id}&section_id={secs[0].id}", data=csrf_free, follow_redirects=True)
    assert b"already invoiced" in again.data                              # one invoice per section
    assert admin.post(f"/invoices/new?engagement_id={eng.id}&section_id={secs[1].id}", data=csrf_free).status_code == 302
    assert admin.post(f"/invoices/new?engagement_id={eng.id}", data=csrf_free).status_code == 302      # overall
    with app.app_context():
        invs = db.session.scalars(select(Invoice).where(Invoice.engagement_id == eng.id)).all()
        by_section = {i.section_id: i for i in invs}
        assert by_section[secs[0].id].total_amount == 8000 and by_section[secs[1].id].total_amount == 6000
        assert by_section[None].total_amount == 14000
    page = admin.get(f"/workshops/{eng.id}").data
    assert b"Section \xc2\xb7 Section A" in page and b"Overall workshop" in page


# ------------------------------------------------------------------ 6 + 9: trainer dashboard and working days

@pytest.fixture()
def trainer(app, admin, outbox):
    _, email, app_id = register(app, admin, outbox, token="signup")
    emp = _approve(app, admin, outbox, app_id, start="2026-08-01", end="2027-01-31")
    me = app.test_client()
    login(me, email)
    return emp, me


def test_trainer_home_shows_duration_salary_and_fees(app, admin, trainer):
    emp, me = trainer
    eng = make_engagement(app, admin, "event")
    admin.post(f"/events/{eng.id}/team", data={"m-employee_id": str(emp.id), "m-role": "trainer", "m-section_id": "",
                                              "m-responsibilities": "", "m-agreed_fee": "5000"})
    admin.post(f"/payroll/structures/{emp.id}", data={"effective_from": "2026-08-01", "reason": "Joining", "c-SALARY": "15000"})
    home = me.get("/me/").data.decode()
    assert "6 months" in home and "15,000.00" in home and "5,000.00" in home and "Events payments" in home
    work = me.get("/me/work").data
    assert eng.title.encode() in work and b"Programs" not in work and b"Projects" not in work   # only what's assigned
    assert b"6 months" in admin.get(f"/employees/{emp.id}").data          # same numbers on the admin side


def test_working_days_submit_approve_correct_with_history(app, admin, trainer):
    from app.models import Attendance, AttendanceHistory
    emp, me = trainer
    d1 = date.today() - timedelta(days=2)
    r = me.post("/me/attendance", data={"action": "submit_day", "work_date": d1.isoformat(), "status": "present",
                                         "work_summary": "Python day 1", "engagement_id": ""}, follow_redirects=True)
    assert b"submitted for approval" in r.data
    assert me.post("/me/attendance", data={"action": "submit_day", "work_date": (date.today() + timedelta(days=3)).isoformat(),
                                            "status": "present", "work_summary": "x"}, follow_redirects=True).data.count(b"future") >= 1
    with app.app_context():
        row = db.session.scalars(select(Attendance).where(Attendance.employee_id == emp.id, Attendance.work_date == d1)).one()
        assert row.approval_status == "submitted"
    assert b"Python day 1" in admin.get("/attendance/approvals").data
    admin.post("/attendance/approvals", data={"action": "approve", "attendance_id": str(row.id)})
    again = me.post("/me/attendance", data={"action": "submit_day", "work_date": d1.isoformat(), "status": "absent",
                                             "work_summary": ""}, follow_redirects=True)
    assert b"already approved" in again.data
    me.post("/me/attendance", data={"action": "correction", "work_date": d1.isoformat(), "status": "half_day",
                                     "work_summary": "Left at lunch", "engagement_id": "", "reason": "Wrong status"})
    page = admin.get("/attendance/approvals").data
    assert b"Wrong status" in page
    from app.models import AttendanceCorrection
    with app.app_context():
        corr = db.session.scalars(select(AttendanceCorrection).where(AttendanceCorrection.employee_id == emp.id)).one()
    admin.post("/attendance/approvals", data={"action": "approve_correction", "correction_id": str(corr.id)})
    # admin edits directly
    admin.post("/attendance/mark", data={"employee_id": str(emp.id), "work_date": d1.isoformat(), "status": "present",
                                         "work_summary": "Full day after all", "engagement_id": "", "note": "Checked register",
                                         "back": "person"})
    with app.app_context():
        row = db.session.get(Attendance, row.id)
        assert (row.status, row.approval_status) == ("present", "approved")
        actions = [h.action for h in db.session.scalars(select(AttendanceHistory).where(
            AttendanceHistory.attendance_id == row.id).order_by(AttendanceHistory.created_at))]
        assert actions == ["submitted", "approved", "correction_requested", "correction_approved", "edited"]
        with pytest.raises(Exception):                                # history is append-only
            db.session.execute(AttendanceHistory.__table__.delete())
            db.session.flush()
        db.session.rollback()
    person = admin.get(f"/attendance/people/{emp.id}?month={d1:%Y-%m}").data
    assert b"Checked register" in person and b"Correction approved" in person


def test_trainer_can_submit_many_past_days_at_once(app, admin, trainer):
    from app.models import Attendance
    emp, me = trainer
    first = date.today().replace(day=1) - timedelta(days=1)
    first = first.replace(day=1)                                          # previous month
    days = [first + timedelta(days=i) for i in range(5)]
    page = me.get(f"/me/attendance?month={first:%Y-%m}").data
    assert b"Select all" in page and b"Deselect all" in page
    r = me.post(f"/me/attendance?month={first:%Y-%m}", data={"action": "submit_many", "days": [d.isoformat() for d in days],
                                                             "status": "on_duty", "work_summary": "Workshop at college",
                                                             "engagement_id": ""}, follow_redirects=True)
    assert b"5 days submitted" in r.data
    with app.app_context():
        rows = db.session.scalars(select(Attendance).where(Attendance.employee_id == emp.id,
                                                           Attendance.work_date.in_(days))).all()
        assert len(rows) == 5 and {r.approval_status for r in rows} == {"submitted"}
        ids = [str(r.id) for r in rows]
    admin.post("/attendance/approvals", data={"action": "approve_selected", "ids": ids})
    reg = admin.get(f"/attendance/?month={first:%Y-%m}&q={emp.employee_code}").data.decode()
    assert re.search(r"<strong>5</strong>", reg)                          # 5 approved working days counted


def test_full_account_number_for_salary_transfer_is_logged(app, admin, trainer):
    from app.models import ActivityLog
    emp, _ = trainer
    r = admin.post(f"/employees/{emp.id}/reveal/bank", data={"next": "/payroll/"}, follow_redirects=True)
    assert b"5505157180" in r.data and b"IFSC" in r.data
    with app.app_context():
        assert db.session.scalars(select(ActivityLog).where(ActivityLog.entity_id == emp.id,
                                                            ActivityLog.action == "view_sensitive")).first()


# ------------------------------------------------------------------ 4: PDFs use the original logo

def test_pdfs_embed_original_logo(app):
    with app.test_request_context():
        from app.services.invoice_pdf import company_context
        ctx = company_context()
        assert ctx["brand_logo_url"].startswith("data:image/png;base64,")
