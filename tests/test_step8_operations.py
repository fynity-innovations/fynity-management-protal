"""Step 8: tasks, attendance & leave, training, announcements, calendar, reports & exports, reminders, dashboards."""
from __future__ import annotations

import io
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.extensions import db
from tests.conftest import admin_login, login
from tests.test_step6_people import _approved_employee


@pytest.fixture()
def admin(app):
    c = app.test_client()
    admin_login(app, c, "Roshan")
    return c


@pytest.fixture()
def staff(app, admin, outbox):
    emp = _approved_employee(app, admin, outbox)
    me = app.test_client()
    login(me, emp.email)
    return emp, me


# ------------------------------------------------------------------ tasks

def test_task_assign_progress_review_and_close(app, admin, staff):
    from app.models import Notification, Task
    emp, me = staff
    title = f"Prepare AI lab {uuid.uuid4().hex[:5]}"
    res = admin.post("/tasks/new", data={"title": title, "description": "Set up laptops", "engagement_id": "",
                                         "assignees": [str(emp.id)], "priority": "high", "status": "todo",
                                         "start_date": "2026-11-20", "due_date": "2026-11-25", "progress_pct": "0"})
    assert res.status_code == 302
    with app.app_context():
        t = db.session.scalars(select(Task).where(Task.title == title)).one()
        assert db.session.scalars(select(Notification).where(Notification.entity_id == t.id)).first()
    assert title.encode() in me.get("/me/tasks").data
    me.post("/me/tasks", data={"task_id": str(t.id), "status": "under_review", "progress_pct": "100",
                               "comment": "All 30 laptops ready"})
    with app.app_context():
        t2 = db.session.get(Task, t.id)
        assert (t2.status, t2.progress_pct) == ("under_review", 100)
    page = admin.get(f"/tasks/{t.id}").data
    assert b"All 30 laptops ready" in page
    assert me.get("/tasks/").status_code == 403
    assert admin.get("/tasks/?status=overdue").status_code == 200


# ------------------------------------------------------------------ attendance & leave

def test_check_in_out_once_and_admin_correction(app, admin, staff):
    from app.models import ActivityLog, Attendance
    emp, me = staff
    me.post("/me/attendance", data={"action": "in"})
    assert b"already checked in" in me.post("/me/attendance", data={"action": "in"}, follow_redirects=True).data
    me.post("/me/attendance", data={"action": "out"})
    with app.app_context():
        a = db.session.scalars(select(Attendance).where(Attendance.employee_id == emp.id)).one()
        assert a.check_in and a.check_out
    admin.post("/attendance/mark", data={"employee_id": str(emp.id), "work_date": a.work_date.isoformat(),
                                         "status": "wfh", "note": "Worked from home"})
    with app.app_context():
        assert db.session.get(Attendance, a.id).status == "wfh"
        assert db.session.scalars(select(ActivityLog).where(ActivityLog.entity_id == a.id,
                                                            ActivityLog.action == "correct")).first()
    assert admin.get("/attendance/").status_code == 200


def test_leave_request_balance_approval_and_register(app, admin, staff):
    from app.models import Attendance, LeaveRequest, LeaveType
    emp, me = staff
    with app.app_context():
        cl = db.session.scalars(select(LeaveType).where(LeaveType.code == "CL")).one()
    start = date(2026, 12, 7)                                   # Mon–Wed
    me.post("/me/attendance", data={"action": "leave", "leave_type_id": str(cl.id), "start_date": start.isoformat(),
                                    "end_date": (start + timedelta(days=2)).isoformat(), "reason": "Family function"})
    assert b"already have leave" in me.post("/me/attendance", data={"action": "leave", "leave_type_id": str(cl.id),
                   "start_date": start.isoformat(), "end_date": start.isoformat()}, follow_redirects=True).data
    assert b"Only 9" in me.post("/me/attendance", data={"action": "leave", "leave_type_id": str(cl.id),
                   "start_date": "2027-01-04", "end_date": "2027-01-16"}, follow_redirects=True).data   # 12 − 3 = 9 left
    with app.app_context():
        req = db.session.scalars(select(LeaveRequest).where(LeaveRequest.employee_id == emp.id)).one()
        assert req.days == Decimal("3")
    assert b"reason for rejecting" in admin.post("/attendance/leave", data={"request_id": str(req.id), "decision": "reject",
                                                                           "note": ""}, follow_redirects=True).data
    admin.post("/attendance/leave", data={"request_id": str(req.id), "decision": "approve", "note": ""})
    with app.app_context():
        assert db.session.get(LeaveRequest, req.id).status == "approved"
        marked = db.session.scalars(select(Attendance).where(Attendance.employee_id == emp.id,
                                                             Attendance.status == "leave")).all()
        assert len(marked) == 3
    assert b"approved" in me.get("/notifications/").data.lower()


# ------------------------------------------------------------------ training & announcements

def test_announcement_reaches_employee_home(app, admin, staff):
    emp, me = staff
    title = f"Diwali holiday {uuid.uuid4().hex[:4]}"
    admin.post("/tasks/announcements", data={"title": title, "body": "Office closed on 1 November.", "audience": "all"})
    assert title.encode() in me.get("/me/").data


# ------------------------------------------------------------------ calendar, reports, exports

def test_calendar_shows_items(app, admin):
    from tests.test_step4_engagements import make_engagement
    eng = make_engagement(app, admin, "workshop", start_date="2026-12-10", end_date="2026-12-12")
    page = admin.get("/calendar/?month=2026-12").data
    assert eng.code.encode() in page
    assert admin.post("/calendar/", data={"title": "Meeting with ITDA", "starts_at": "2026-12-15T11:00"}).status_code == 302
    assert b"Meeting with ITDA" in admin.get("/calendar/?month=2026-12").data


@pytest.mark.parametrize("key", ["monthly", "pnl", "receivables", "engagements", "bank", "founders", "salary",
                                 "workshops", "operations"])
def test_every_report_renders_and_exports(app, admin, key):
    for preset in ("this_month", "this_quarter", "this_fy", "last_fy"):
        assert admin.get(f"/reports/{key}?period={preset}").status_code == 200, preset
    csv = admin.get(f"/reports/{key}?period=custom&from=2026-01-01&to=2026-12-31&format=csv")
    assert csv.status_code == 200 and csv.mimetype == "text/csv"
    xlsx = admin.get(f"/reports/{key}?period=custom&from=2026-04-01&to=2026-11-30&format=xlsx")
    assert xlsx.status_code == 200 and xlsx.data[:2] == b"PK"            # zip container = valid .xlsx


def test_pnl_separates_cash_and_invoiced(app, admin):
    from app.services import reports
    with app.app_context():
        rep = reports.pnl(date(2026, 4, 1), date(2027, 3, 31))
        labels = [r[0] for r in rep.tables[0].rows]
        assert labels[:4] == ["Revenue", "Operating expenses (company paid)",
                              "Expenses paid personally by founders / staff", "Operating profit"]
        assert rep.tables[0].columns == ["Line", "Cash basis", "Invoiced basis"]


def test_reports_are_admin_only(app, staff):
    _, me = staff
    assert me.get("/reports/").status_code == 403
    assert me.get("/reports/pnl?format=csv").status_code == 403
    assert me.get("/calendar/").status_code == 403


# ------------------------------------------------------------------ reminders & dashboards

def test_reminders_are_sent_once(app, admin):
    from app.models import Notification
    from app.services.reminders import run_daily
    from tests.test_step4_engagements import add_phase, make_engagement
    today = date(2026, 11, 21)
    eng = make_engagement(app, admin, "project", contract="50000")
    add_phase(admin, eng, "Milestone", "50000", due=(today + timedelta(days=7)).isoformat())
    with app.test_request_context():
        first = run_daily(today)
        db.session.commit()
        second = run_daily(today)
        db.session.commit()
        assert first["payment_due"] >= 1 and second["payment_due"] == 0
        assert db.session.scalars(select(Notification).where(Notification.type == "payment_due")).first()


def test_dashboards_render_with_widgets(app, admin, staff):
    _, me = staff
    page = admin.get("/dashboard/").data
    assert b"Needs your attention" in page and b"<svg" in page
    home = me.get("/me/").data
    assert b"Open tasks" in home
    for url in ("/me/tasks", "/me/attendance", "/me/claims", "/me/payslips", "/me/profile"):
        assert me.get(url).status_code == 200, url


def test_category_and_single_engagement_reports_download(app, admin):
    from tests.test_step4_engagements import make_engagement
    ws = make_engagement(app, admin, "workshop")
    pr = make_engagement(app, admin, "program")
    page = admin.get("/reports/portfolio?type=workshop&period=custom&from=2026-01-01&to=2026-12-31").data.decode()
    table = page.split("money &amp; profit</h2>", 1)[-1]
    assert ws.title in table and pr.title not in table and ">Program<" not in table
    allp = admin.get("/reports/portfolio?period=custom&from=2026-01-01&to=2026-12-31").data.decode()
    assert "Summary by category" in allp
    for fmt, ctype in (("pdf", "application/pdf"), ("xlsx", "spreadsheetml"), ("csv", "text/csv")):
        r = admin.get(f"/reports/portfolio?type=workshop&period=custom&from=2026-01-01&to=2026-12-31&format={fmt}")
        assert r.status_code == 200 and ctype in r.headers["Content-Type"]
    r = admin.get(f"/reports/engagement?engagement={ws.id}&format=pdf")
    assert r.status_code == 200 and r.data[:5] == b"%PDF-" and ws.code in r.headers["Content-Disposition"]
    view = admin.get(f"/reports/engagement?engagement={ws.id}").data.decode()
    for t in ("Summary", "Payment phases", "Invoices", "Expenses", "Trainers &amp; pay"):
        assert t in view, t
    assert admin.get(f"/reports/engagement?engagement={ws.id}&format=xlsx").status_code == 200
    assert b"Report" in admin.get(f"/workshops/{ws.id}").data and b"Download" in admin.get("/workshops/").data
    assert admin.get("/reports/engagement?engagement=nope").status_code == 200
