"""Meetings: one event on the main calendar, sent to people.

Linking a meeting to a project / workshop / program / event invites everyone on its team (and the coordinator);
admins can also pick people one by one. Every invitee sees it on their own calendar, gets a notification and an
email with a calendar invite (.ics) so it lands in Google / Outlook calendars too.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from flask import current_app
from sqlalchemy import select, text

from app.extensions import db
from app.models import (CalendarEvent, CalendarEventAttendee, CalendarEventGuest, Employee, Engagement,
                        EngagementMember, User)
from app.services import audit
from app.services.notify import notify
from app.utils.dates import IST


class MeetingError(ValueError):
    pass


def team_user_ids(eng: Engagement) -> set:
    emp_ids = set(db.session.scalars(select(EngagementMember.employee_id).where(
        EngagementMember.engagement_id == eng.id, EngagementMember.removed_at.is_(None))))
    if eng.coordinator_id:
        emp_ids.add(eng.coordinator_id)
    if not emp_ids:
        return set()
    return {u for u in db.session.scalars(select(Employee.user_id).where(Employee.id.in_(emp_ids))) if u}


def _ics(ev: CalendarEvent, organizer: str, attendees: list[User]) -> bytes:
    def fmt(dt: datetime) -> str:
        return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    def esc(s: str) -> str:
        return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

    end = ev.ends_at or ev.starts_at + timedelta(hours=1)
    desc = "\n\n".join(x for x in [ev.notes or "", f"Join: {ev.meeting_url}" if ev.meeting_url else ""] if x)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Fynity Innovations//Portal//EN", "METHOD:REQUEST",
             "BEGIN:VEVENT", f"UID:{ev.id}@fynity-portal", f"DTSTAMP:{fmt(datetime.now(timezone.utc))}",
             f"DTSTART:{fmt(ev.starts_at)}", f"DTEND:{fmt(end)}", f"SUMMARY:{esc(ev.title)}",
             f"DESCRIPTION:{esc(desc)}", f"LOCATION:{esc(ev.meeting_url or ev.location or '')}",
             f"ORGANIZER;CN=Fynity Innovations:mailto:{organizer}"]
    if ev.meeting_url:
        lines.append(f"URL:{ev.meeting_url}")
    for u in attendees:
        lines.append(f"ATTENDEE;CN={esc(u.full_name)};ROLE=REQ-PARTICIPANT;RSVP=TRUE:mailto:{u.email}")
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return ("\r\n".join(lines) + "\r\n").encode()


def create(*, title: str, starts_at: datetime, ends_at: datetime | None, actor, location: str | None = None,
           meeting_url: str | None = None, notes: str | None = None, engagement_id=None, client_id=None,
           user_ids: list | None = None, invite_team: bool = True, send_email: bool = True,
           employee_ids: list | None = None) -> CalendarEvent:
    title = (title or "").strip()
    if not title:
        raise MeetingError("Give the meeting a title.")
    if ends_at and ends_at <= starts_at:
        raise MeetingError("The meeting must end after it starts.")
    url = (meeting_url or "").strip() or None
    if url and not url.startswith(("http://", "https://")):
        url = "https://" + url
    eng = db.session.get(Engagement, engagement_id) if engagement_id else None
    if eng is not None and not client_id and eng.client_id:
        client_id = eng.client_id
    ev = CalendarEvent(title=title[:200], starts_at=starts_at, ends_at=ends_at, location=(location or "").strip() or None,
                       meeting_url=url, notes=(notes or "").strip() or None, created_by=actor.id,
                       engagement_id=eng.id if eng else None, client_id=client_id)
    db.session.add(ev)
    db.session.flush()
    invitees = {uuid.UUID(str(u)) for u in (user_ids or []) if u}
    guests: list[Employee] = []
    for eid in {uuid.UUID(str(x)) for x in (employee_ids or []) if x}:
        emp = db.session.get(Employee, eid)
        if emp is None or emp.deleted_at is not None:
            continue
        db.session.add(CalendarEventGuest(event_id=ev.id, employee_id=emp.id))
        if emp.user_id:
            invitees.add(emp.user_id)
        else:
            guests.append(emp)                 # no portal login: email invite only
    if eng is not None and invite_team:
        invitees |= team_user_ids(eng)
    invitees.discard(actor.id)
    users = db.session.scalars(select(User).where(User.id.in_(invitees), User.status != "deactivated")).all() if invitees else []
    for u in users:
        db.session.add(CalendarEventAttendee(event_id=ev.id, user_id=u.id))
    db.session.flush()
    local = starts_at.astimezone(IST)
    if users:
        notify([u.id for u in users], "meeting", f"Meeting: {ev.title}",
               f"{local:%a %d %b %Y, %I:%M %p}" + (f" · {ev.location}" if ev.location else ""),
               link="/me/calendar", entity_type="calendar_event", entity_id=ev.id, email=False)
    if send_email and (users or guests):
        _email_invites(ev, users, actor, guests)
    audit.record("create", "calendar_event", ev.id, module="calendar", actor=actor,
                 new={"title": ev.title, "starts_at": starts_at, "invited": len(users) + len(guests),
                      "engagement_id": ev.engagement_id})
    return ev


def _email_invites(ev: CalendarEvent, users: list[User], actor, guests: list[Employee] | None = None) -> None:
    from app.services import outbox
    from app.services.invoices import company
    c = company()
    organizer = c.email or "no-reply@fynityinnovations.com"
    ics = _ics(ev, organizer, users)
    local = ev.starts_at.astimezone(IST)
    end = (ev.ends_at or ev.starts_at + timedelta(hours=1)).astimezone(IST)
    facts = [("When", f"{local:%a, %d %b %Y · %I:%M %p} – {end:%I:%M %p} IST")]
    if ev.location:
        facts.append(("Where", ev.location))
    if ev.engagement_id:
        e = db.session.get(Engagement, ev.engagement_id)
        if e:
            facts.append(("About", f"{e.code} · {e.title}"))
    emp_by_user = dict(db.session.execute(select(Employee.user_id, Employee.id)
                                          .where(Employee.user_id.in_([u.id for u in users]))).all()) if users else {}
    from types import SimpleNamespace
    people = list(users) + [SimpleNamespace(id=None, full_name=g.full_name, email=g.email, _emp=g.id)
                            for g in (guests or []) if g.email and not g.email.endswith("fynity.invalid")]
    for u in people:
        message = (f"Dear {u.full_name.split()[0]},\n\nYou're invited to “{ev.title}”."
                   + (f"\n\n{ev.notes}" if ev.notes else "")
                   + "\n\nThe calendar invite is attached — open it to add the meeting to your calendar.")
        try:
            outbox.send(to=u.email, subject=f"Invitation: {ev.title} · {local:%d %b, %I:%M %p}", message=message,
                        kind="meeting", trigger="auto", category="meeting",
                        attachments=[("invite.ics", ics, "text/calendar")], facts=facts,
                        badge="Meeting invite",
                        button=("Join meeting", ev.meeting_url) if ev.meeting_url else None, actor=actor,
                        employee_id=emp_by_user.get(u.id) or getattr(u, "_emp", None), engagement_id=ev.engagement_id)
        except outbox.OutboxError:
            current_app.logger.warning("meeting invite to %s skipped", u.email)


def attendees(event_id) -> list:
    """Everyone invited: portal users plus employees / trainers without a login."""
    from types import SimpleNamespace
    users = db.session.scalars(select(User).join(CalendarEventAttendee, CalendarEventAttendee.user_id == User.id)
                               .where(CalendarEventAttendee.event_id == event_id).order_by(User.full_name)).all()
    seen = {u.id for u in users}
    extra = db.session.scalars(select(Employee).join(CalendarEventGuest, CalendarEventGuest.employee_id == Employee.id)
                               .where(CalendarEventGuest.event_id == event_id)).all()
    out = list(users)
    for e in extra:
        if e.user_id not in seen:
            out.append(SimpleNamespace(id=None, full_name=e.full_name,
                                       email="" if e.email.endswith("fynity.invalid") else e.email + " · no portal login"))
    return sorted(out, key=lambda x: x.full_name)


def for_user(user, start: datetime, end: datetime) -> list:
    """Meetings a person is invited to (or created), for their calendar."""
    return db.session.execute(text("""
        SELECT DISTINCT ev.*, e.code AS eng_code, e.title AS eng_title, u.full_name AS organizer
        FROM calendar_events ev
        LEFT JOIN calendar_event_attendees a ON a.event_id = ev.id
        LEFT JOIN engagements e ON e.id = ev.engagement_id
        LEFT JOIN users u ON u.id = ev.created_by
        WHERE (a.user_id = :u OR ev.created_by = :u) AND ev.starts_at >= :s AND ev.starts_at < :e
        ORDER BY ev.starts_at"""), {"u": user.id, "s": start, "e": end}).mappings().all()
