"""Tasks assigned to admins and trainers with completion notifications; meetings invite a team and land on calendars."""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select

from app.extensions import db
from tests.conftest import login
from tests.test_step4_engagements import make_engagement
from tests.test_step6_people import register
from tests.test_step9_changes import _approve, admin  # noqa: F401  (fixture)


def _trainer(app, admin, outbox):
    _, email, app_id = register(app, admin, outbox, token="signup")
    emp = _approve(app, admin, outbox, app_id)
    me = app.test_client()
    login(me, email)
    return emp, me


def _admin_ids(app):
    from app.models import User
    with app.app_context():
        users = db.session.scalars(select(User).where(User.role == "admin")).all()
        return [str(u.id) for u in sorted(users, key=lambda u: not u.full_name.startswith("Roshan"))]


def test_task_for_admin_and_trainer_with_completion(app, admin, outbox):
    from app.models import Notification, Task, TaskComment
    emp, me = _trainer(app, admin, outbox)
    admins = _admin_ids(app)
    due = (date.today() + timedelta(days=3)).isoformat()
    res = admin.post("/tasks/new", data={"title": "Prepare NEC lab", "description": "", "engagement_id": "",
                                         "priority": "high", "status": "todo", "start_date": "", "due_date": due,
                                         "progress_pct": "0", "assignees": [str(emp.id)], "admin_assignees": admins[:1],
                                         "completion_note": ""})
    assert res.status_code == 302
    with app.app_context():
        task = db.session.scalars(select(Task).where(Task.title == "Prepare NEC lab")).one()
        tid = task.id
    assert "Prepare NEC lab" in admin.get("/tasks/?mine=1").data.decode()
    assert "(admin)" in admin.get("/tasks/").data.decode()

    # trainer must comment when marking done; admins get notified with it
    r = me.post("/me/tasks", data={"task_id": str(tid), "status": "under_review", "progress_pct": "100", "comment": ""},
                follow_redirects=True)
    assert b"Add a short comment" in r.data
    me.post("/me/tasks", data={"task_id": str(tid), "status": "under_review", "progress_pct": "100",
                               "comment": "Lab ready, 60 systems tested"})
    with app.app_context():
        n = db.session.scalars(select(Notification).where(Notification.type == "task_completed")).all()
        assert n and "Lab ready" in n[-1].body

    # admin closing it needs a completion comment too
    base = {"title": "Prepare NEC lab", "description": "", "engagement_id": "", "priority": "high",
            "status": "completed", "start_date": "", "due_date": due, "progress_pct": "100",
            "assignees": [str(emp.id)], "admin_assignees": admins[:1]}
    r = admin.post(f"/tasks/{tid}", data={**base, "completion_note": ""}, follow_redirects=True)
    assert b"Add a completion comment" in r.data
    admin.post(f"/tasks/{tid}", data={**base, "completion_note": "Checked and closed"})
    with app.app_context():
        assert db.session.get(Task, tid).status == "completed"
        bodies = [c.body for c in db.session.scalars(select(TaskComment).where(TaskComment.task_id == tid))]
        assert any("Checked and closed" in b for b in bodies) and any("Lab ready" in b for b in bodies)
    page = admin.get(f"/tasks/{tid}").data.decode()
    assert "Tracking" in page and "posted progress" in page


def test_meeting_invites_team_and_shows_on_their_calendar(app, admin, outbox):
    from app.models import CalendarEventAttendee
    emp, me = _trainer(app, admin, outbox)
    eng = make_engagement(app, admin, "program")
    admin.post(f"/programs/{eng.id}/team", data={"m-employee_id": str(emp.id), "m-role": "trainer", "m-section_id": "",
                                                "m-responsibilities": "", "m-agreed_fee": ""})
    when = (date.today() + timedelta(days=2)).isoformat() + "T10:30"
    outbox.clear()
    res = admin.post("/calendar/meetings/new", data={
        "title": "Aarohan weekly review", "starts_at": when, "ends_at": "", "location": "",
        "meeting_url": "meet.google.com/abc-defg-hij", "notes": "Agenda: attendance, module 4",
        "engagement_id": str(eng.id), "client_id": "", "invite_team": "y", "send_email": "y", "next": ""})
    assert res.status_code == 302 and "/calendar/meetings/" in res.headers["Location"]
    with app.app_context():
        assert db.session.scalars(select(CalendarEventAttendee)).all()
    mail = [m for m in outbox if m["subject"].startswith("Invitation: Aarohan weekly review")]
    assert mail and mail[0]["attachments"][0][0] == "invite.ics" and "Join meeting" in mail[0]["html"]
    cal = me.get("/me/calendar").data.decode()
    assert "Aarohan weekly review" in cal and "https://meet.google.com/abc-defg-hij" in cal and "Agenda" in cal
    detail = admin.get(res.headers["Location"]).data.decode()
    assert emp.full_name in detail and "Join meeting" in detail


def test_trainer_creates_task_for_colleague_and_admin(app, admin, outbox):
    from app.models import Notification, Task, TaskAssignee, TaskUserAssignee
    t1, me1 = _trainer(app, admin, outbox)
    t2, me2 = _trainer(app, admin, outbox)
    roshan = _admin_ids(app)[0]
    page = me1.get("/me/tasks").data.decode()
    assert "New task" in page and "Assigned to me" in page and "Created by me" in page
    r = me1.post("/me/tasks", data={"action": "create", "title": "Share Day 2 slides", "description": "",
                                    "due_date": "", "priority": "high", "assignees": [str(t2.id)],
                                    "admin_assignees": [roshan]})
    assert r.status_code == 302
    with app.app_context():
        task = db.session.scalars(select(Task).where(Task.title == "Share Day 2 slides")).one()
        tid = task.id
        assert db.session.get(TaskAssignee, (tid, t2.id)) and db.session.scalars(
            select(TaskUserAssignee).where(TaskUserAssignee.task_id == tid)).one()
    assert "Share Day 2 slides" in me2.get("/me/tasks").data.decode()             # the colleague sees it
    assert "Share Day 2 slides" in admin.get("/tasks/mine").data.decode()         # the admin's My tasks
    assert "Share Day 2 slides" in me1.get("/me/tasks?tab=created").data.decode()
    # nobody else can close it; the creator can, with a comment
    r = me2.post("/me/tasks", data={"action": "close", "task_id": str(tid), "comment": "done"}, follow_redirects=True)
    assert b"Only the person who created" in r.data
    me1.post("/me/tasks", data={"action": "close", "task_id": str(tid), "comment": "All slides shared"})
    with app.app_context():
        assert db.session.get(Task, tid).status == "completed"
        n = db.session.scalars(select(Notification).where(Notification.type == "task_completed",
                                                          Notification.body.like("%All slides shared%"))).all()
        assert n
    r = me1.post("/me/tasks", data={"action": "create", "title": "Nobody", "assignees": [], "admin_assignees": []},
                 follow_redirects=True)
    assert b"Choose who should do this task" in r.data


def test_meeting_with_hand_picked_trainer_and_no_login_trainer(app, admin, outbox):
    from app.models import CalendarEventGuest, Employee
    emp, me = _trainer(app, admin, outbox)
    admin.post("/employees/quick-trainer", data={"full_name": "Guest Expert", "email": "guest.expert@example.com",
                                                 "phone": "", "designation": "Trainer", "notes": "", "employee_type": "trainer",
                                                 "engagement_id": "", "section_id": "", "start_date": "", "end_date": "",
                                                 "agreed_fee": "", "amount_paid": "", "paid_on": "", "bank_account_id": "",
                                                 "payment_method": "", "reference_no": ""})
    with app.app_context():
        guest = db.session.scalars(select(Employee).where(Employee.full_name == "Guest Expert")).one()
    form = admin.get("/calendar/meetings/new").data.decode()
    assert "Employees &amp; trainers" in form and emp.full_name in form and "Guest Expert" in form and "email only" in form
    when = (date.today() + timedelta(days=3)).isoformat() + "T15:00"
    outbox.clear()
    res = admin.post("/calendar/meetings/new", data={
        "title": "Curriculum sync", "starts_at": when, "ends_at": "", "location": "", "meeting_url": "", "notes": "",
        "engagement_id": "", "client_id": "", "employee_ids": [str(emp.id), str(guest.id)], "send_email": "y", "next": ""})
    assert res.status_code == 302
    assert {m["to"] for m in outbox if m["subject"].startswith("Invitation: Curriculum sync")} == {emp.email, guest.email}
    assert "Curriculum sync" in me.get("/me/calendar").data.decode()
    detail = admin.get(res.headers["Location"]).data.decode()
    assert "Guest Expert" in detail and emp.full_name in detail
    with app.app_context():
        assert len(db.session.scalars(select(CalendarEventGuest)).all()) >= 2
