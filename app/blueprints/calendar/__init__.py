"""Overview → Calendar: dates from every module in one month view, plus manual meetings (PRD §21.1)."""
from __future__ import annotations

import calendar as cal
from datetime import date, datetime, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select, text

from app.blueprints.auth.forms import EmptyForm
from app.extensions import db
from app.models import CalendarEvent
from app.security.decorators import require_admin
from app.services import audit
from app.utils.dates import IST, today_ist

bp = Blueprint("calendar", __name__, url_prefix="/calendar")
bp.before_request(require_admin)
ENG_EP = {"project": "projects", "workshop": "workshops", "program": "programs", "event": "events"}


def month_items(first: date, last: date) -> dict[date, list[dict]]:
    items: dict = {}

    def add(d, kind, label, link):
        if d and first <= d <= last:
            items.setdefault(d, []).append({"kind": kind, "label": label, "link": link})

    for r in db.session.execute(text("""SELECT id, type, code, title, start_date, end_date FROM engagements
            WHERE deleted_at IS NULL AND archived_at IS NULL AND status <> 'cancelled'
              AND (start_date BETWEEN :a AND :b OR end_date BETWEEN :a AND :b)"""),
            {"a": first, "b": last}).mappings():
        link = url_for(f"{ENG_EP[r.type]}.detail", eng_id=r.id)
        add(r.start_date, r.type, f"▶ {r.code} starts · {r.title}", link)
        if r.end_date != r.start_date:
            add(r.end_date, r.type, f"■ {r.code} ends", link)
    for r in db.session.execute(text("""SELECT p.name, p.expected_date, p.balance, e.id, e.type, e.code FROM v_payment_phase_status p
            JOIN engagements e ON e.id = p.engagement_id WHERE p.balance > 0 AND e.deleted_at IS NULL
            AND p.expected_date BETWEEN :a AND :b"""), {"a": first, "b": last}).mappings():
        add(r.expected_date, "payment", f"₹ {r.code} · {r.name} (₹{r.balance:,.0f})",
            url_for(f"{ENG_EP[r.type]}.detail", eng_id=r.id, tab="payments"))
    for r in db.session.execute(text("""SELECT i.id, i.invoice_no, i.due_date, b.balance_due FROM invoices i
            JOIN v_invoice_balance b ON b.id = i.id WHERE i.status IN ('issued','partially_paid')
            AND i.due_date BETWEEN :a AND :b"""), {"a": first, "b": last}).mappings():
        add(r.due_date, "invoice", f"Invoice {r.invoice_no} due", url_for("invoices.detail", inv_id=r.id))
    for r in db.session.execute(text("""SELECT id, title, due_date FROM tasks WHERE deleted_at IS NULL AND status <> 'completed'
            AND due_date BETWEEN :a AND :b"""), {"a": first, "b": last}).mappings():
        add(r.due_date, "task", f"Task: {r.title}", url_for("tasks.detail", task_id=r.id))
    for r in db.session.execute(text("""SELECT l.start_date, l.end_date, e.full_name FROM leave_requests l
            JOIN employees e ON e.id = l.employee_id WHERE l.status = 'approved' AND l.start_date <= :b AND l.end_date >= :a"""),
            {"a": first, "b": last}).mappings():
        d = max(r.start_date, first)
        while d <= min(r.end_date, last):
            add(d, "leave", f"{r.full_name} on leave", url_for("attendance.leave", status="approved"))
            d += timedelta(days=1)
    lo = datetime.combine(first, datetime.min.time(), IST)
    hi = datetime.combine(last + timedelta(days=1), datetime.min.time(), IST)
    # meetings scheduled from the calendar, a client page or a workshop / project page
    for r in db.session.execute(text("""SELECT ev.title, ev.starts_at, ev.client_id, ev.engagement_id, e.type, c.name AS client
            FROM calendar_events ev LEFT JOIN engagements e ON e.id = ev.engagement_id LEFT JOIN clients c ON c.id = ev.client_id
            WHERE ev.starts_at >= :lo AND ev.starts_at < :hi ORDER BY ev.starts_at"""), {"lo": lo, "hi": hi}).mappings():
        local = r.starts_at.astimezone(IST)
        if r.engagement_id:
            link = url_for(f"{ENG_EP[r.type]}.detail", eng_id=r.engagement_id)
        elif r.client_id:
            link = url_for("clients.detail", client_id=r.client_id, _anchor="interactions")
        else:
            link = url_for("calendar.index", month=local.strftime("%Y-%m"))
        add(local.date(), "meeting", f"{local:%H:%M} {r.title}" + (f" · {r.client}" if r.client and r.client not in r.title else ""), link)
    # meetings / calls / visits logged on client records, and their follow-up dates
    for r in db.session.execute(text("""SELECT i.kind, i.occurred_at, i.summary, i.next_follow_up, c.id AS client_id, c.name
            FROM client_interactions i JOIN clients c ON c.id = i.client_id
            WHERE (i.occurred_at >= :lo AND i.occurred_at < :hi) OR i.next_follow_up BETWEEN :a AND :b"""),
            {"lo": lo, "hi": hi, "a": first, "b": last}).mappings():
        link = url_for("clients.detail", client_id=r.client_id, _anchor="interactions")
        if lo <= r.occurred_at < hi and r.kind in ("meeting", "visit", "call"):
            local = r.occurred_at.astimezone(IST)
            add(local.date(), "meeting", f"{local:%H:%M} {r.kind.capitalize()} · {r.name}", link)
        if r.next_follow_up:
            add(r.next_follow_up, "task", f"Follow up · {r.name}", link)
    return items


@bp.post("/schedule")
def schedule():
    """Schedule a meeting from a client or workshop / project page; it appears on the main calendar."""
    from app.models import Client, Engagement
    from app.security import safe_next
    from app.utils.params import as_uuid
    back = safe_next(request.form.get("next")) or url_for("calendar.index")
    if not EmptyForm().validate_on_submit():
        flash("Form expired, try again.", "error")
        return redirect(back)
    try:
        starts = datetime.fromisoformat(request.form["starts_at"]).replace(tzinfo=IST)
        title = request.form["title"].strip()
        if not title:
            raise ValueError
    except (KeyError, ValueError):
        flash("Enter a title and a date/time for the meeting.", "error")
        return redirect(back)
    eng = db.session.get(Engagement, as_uuid(request.form.get("engagement_id"))) if as_uuid(request.form.get("engagement_id")) else None
    client = db.session.get(Client, as_uuid(request.form.get("client_id"))) if as_uuid(request.form.get("client_id")) else None
    if eng is not None and client is None and eng.client_id:
        client = db.session.get(Client, eng.client_id)
    from app.services import meetings
    meetings.create(title=title, starts_at=starts, ends_at=None, actor=current_user,
                    location=request.form.get("location"), notes=request.form.get("notes"),
                    meeting_url=request.form.get("meeting_url"), engagement_id=eng.id if eng else None,
                    client_id=client.id if client else None, invite_team=bool(eng))
    db.session.commit()
    flash(f"Meeting scheduled for {starts:%d-%m-%Y %H:%M} — it's on the calendar.", "success")
    return redirect(back)


@bp.route("/meetings/new", methods=["GET", "POST"])
def new_meeting():
    """Full meeting form: link, description, the team of a project / workshop, or people picked one by one."""
    from app.models import Client, Engagement, User
    from app.security import safe_next
    from app.services import meetings
    from app.utils.params import as_uuid
    back = safe_next(request.values.get("next")) or url_for("calendar.index")
    engs = db.session.scalars(select(Engagement).where(Engagement.deleted_at.is_(None), Engagement.archived_at.is_(None))
                              .order_by(Engagement.start_date.desc().nullslast())).all()
    from app.models import Employee
    people = db.session.scalars(select(User).where(User.role == "admin", User.status.in_(("active", "pending_setup")),
                                                   User.id != current_user.id).order_by(User.full_name)).all()
    staff = db.session.scalars(select(Employee).where(Employee.deleted_at.is_(None), Employee.archived_at.is_(None),
                                                      Employee.status == "active", Employee.employee_type != "founder")
                               .order_by(Employee.full_name)).all()
    picked_emps = set(request.form.getlist("employee_ids")) if request.method == "POST" else set()
    values = {k: request.values.get(k, "") for k in ("title", "starts_at", "ends_at", "location", "meeting_url", "notes",
                                                     "engagement_id", "client_id")}
    picked = set(request.form.getlist("user_ids")) if request.method == "POST" else set()
    if request.method == "POST":
        if not EmptyForm().validate_on_submit():
            abort(400)
        try:
            starts = datetime.fromisoformat(values["starts_at"]).replace(tzinfo=IST)
            ends = datetime.fromisoformat(values["ends_at"]).replace(tzinfo=IST) if values["ends_at"] else None
        except ValueError:
            flash("Pick the date and time of the meeting.", "error")
        else:
            try:
                ev = meetings.create(title=values["title"], starts_at=starts, ends_at=ends, actor=current_user,
                                     location=values["location"], meeting_url=values["meeting_url"], notes=values["notes"],
                                     engagement_id=as_uuid(values["engagement_id"]), client_id=as_uuid(values["client_id"]),
                                     user_ids=list(picked), invite_team=request.form.get("invite_team") == "y",
                                     send_email=request.form.get("send_email") == "y",
                                     employee_ids=list(picked_emps))
            except meetings.MeetingError as exc:
                db.session.rollback()
                flash(str(exc), "error")
            else:
                db.session.commit()
                n = len(meetings.attendees(ev.id))
                flash(f"Meeting scheduled — {n} {'person' if n == 1 else 'people'} invited." if n
                      else "Meeting added to the calendar.", "success")
                return redirect(url_for("calendar.meeting", event_id=ev.id))
    client = db.session.get(Client, as_uuid(values["client_id"])) if as_uuid(values["client_id"]) else None
    return render_template("calendar/meeting_form.html", values=values, engs=engs, people=people, picked=picked,
                           staff=staff, picked_emps=picked_emps,
                           back=back, client=client, empty=EmptyForm(),
                           team_counts={e.id: len(meetings.team_user_ids(e)) for e in engs})


@bp.get("/meetings/<uuid:event_id>")
def meeting(event_id):
    from app.models import Engagement, User
    from app.services import meetings
    ev = db.session.get(CalendarEvent, event_id) or abort(404)
    eng = db.session.get(Engagement, ev.engagement_id) if ev.engagement_id else None
    return render_template("calendar/meeting.html", ev=ev, eng=eng, people=meetings.attendees(ev.id),
                           organizer=db.session.get(User, ev.created_by) if ev.created_by else None, eng_ep=ENG_EP)


def meetings_for(client_id=None, engagement_id=None) -> list:
    """Upcoming and recent scheduled meetings for a client or engagement page."""
    where = "ev.client_id = :c" if client_id else "ev.engagement_id = :g"
    return db.session.execute(text(f"""SELECT ev.*, e.code AS eng_code, u.full_name AS created_by_name
        FROM calendar_events ev LEFT JOIN engagements e ON e.id = ev.engagement_id LEFT JOIN users u ON u.id = ev.created_by
        WHERE {where} ORDER BY ev.starts_at DESC LIMIT 30"""), {"c": client_id, "g": engagement_id}).mappings().all()


@bp.route("/", methods=["GET", "POST"])
def index():
    if request.method == "POST":
        if not EmptyForm().validate_on_submit():
            flash("Form expired, try again.", "error")
        else:
            try:
                starts = datetime.fromisoformat(request.form["starts_at"]).replace(tzinfo=IST)
                title = request.form["title"].strip()
                if not title:
                    raise ValueError
            except (KeyError, ValueError):
                flash("Enter a title and a date/time.", "error")
            else:
                ev = CalendarEvent(title=title[:200], starts_at=starts, location=(request.form.get("location") or "").strip() or None,
                                   notes=(request.form.get("notes") or "").strip() or None, created_by=current_user.id)
                db.session.add(ev)
                db.session.flush()
                audit.record("create", "calendar_event", ev.id, module="calendar", new={"title": ev.title})
                db.session.commit()
                flash("Added to the calendar.", "success")
                return redirect(url_for("calendar.index", month=starts.strftime("%Y-%m")))
    try:
        first = date.fromisoformat((request.args.get("month") or today_ist().strftime("%Y-%m")) + "-01")
    except ValueError:
        first = today_ist().replace(day=1)
    last = first.replace(day=cal.monthrange(first.year, first.month)[1])
    weeks = cal.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month)
    return render_template("calendar/index.html", first=first, weeks=weeks, items=month_items(weeks[0][0], weeks[-1][-1]),
                           today=today_ist(), prev=(first - timedelta(days=1)).replace(day=1),
                           nxt=(last + timedelta(days=1)), empty=EmptyForm())
