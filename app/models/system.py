"""Notifications, announcements, calendar, reminders and the append-only audit log."""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Index, PrimaryKeyConstraint, false, text, true
from sqlalchemy.dialects.postgresql import INET

from app.models.base import Base, CreatedAt, CreatedBy, Mapped, UUIDPk, check_in, fk, mapped_column, user_fk


class Notification(UUIDPk, CreatedAt, Base):
    __tablename__ = "notifications"

    user_id: Mapped[uuid.UUID] = user_fk()
    type: Mapped[str]                     # 'application_submitted','claim_submitted','payslip_published',...
    title: Mapped[str]
    body: Mapped[str | None]              # never salary / ID / bank data
    link_url: Mapped[str | None]
    entity_type: Mapped[str | None]
    entity_id: Mapped[uuid.UUID | None]
    is_read: Mapped[bool] = mapped_column(server_default=false())
    read_at: Mapped[datetime | None]
    emailed_at: Mapped[datetime | None]

    __table_args__ = (
        Index("ix_notifications_user_unread", "user_id", text("created_at DESC"),
              postgresql_where=text("NOT is_read")),
    )


class NotificationPreference(Base):
    __tablename__ = "notification_preferences"

    user_id: Mapped[uuid.UUID] = user_fk()
    type: Mapped[str]
    in_app: Mapped[bool] = mapped_column(server_default=true())
    email: Mapped[bool] = mapped_column(server_default=true())

    __table_args__ = (PrimaryKeyConstraint("user_id", "type"),)


class Announcement(UUIDPk, CreatedAt, CreatedBy, Base):
    __tablename__ = "announcements"

    title: Mapped[str]
    body: Mapped[str]
    audience: Mapped[str] = mapped_column(server_default="all")
    published_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]

    __table_args__ = (check_in("audience", "all", "admins", "employees"),)


class CalendarEvent(UUIDPk, CreatedAt, CreatedBy, Base):
    """Manual entries only (meetings). Other calendar items come from dates in their own tables."""
    __tablename__ = "calendar_events"

    title: Mapped[str]
    starts_at: Mapped[datetime]
    ends_at: Mapped[datetime | None]
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id")
    client_id: Mapped[uuid.UUID | None] = fk("clients.id")
    location: Mapped[str | None]
    notes: Mapped[str | None]
    meeting_url: Mapped[str | None]                     # Google Meet / Zoom / Teams link


class CalendarEventGuest(Base):
    """Employees / trainers invited to a meeting (also those without a portal login — they get the email invite)."""
    __tablename__ = "calendar_event_guests"

    event_id: Mapped[uuid.UUID] = fk("calendar_events.id", primary_key=True)
    employee_id: Mapped[uuid.UUID] = fk("employees.id", primary_key=True)


class CalendarEventAttendee(Base):
    """Who a meeting was sent to — it shows on their calendar (and they get an email invite)."""
    __tablename__ = "calendar_event_attendees"

    event_id: Mapped[uuid.UUID] = fk("calendar_events.id", primary_key=True)
    user_id: Mapped[uuid.UUID] = fk("users.id", primary_key=True)


class ReminderLog(Base):
    """Makes the daily reminder job idempotent."""
    __tablename__ = "reminder_log"

    reminder_key: Mapped[str] = mapped_column(primary_key=True)   # 'invoice_overdue:<id>:2026-11-21'
    sent_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class ActivityLog(Base):
    """Append-only audit trail (UPDATE/DELETE blocked by trigger)."""
    __tablename__ = "activity_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    actor_user_id: Mapped[uuid.UUID | None] = user_fk()
    actor_name: Mapped[str | None]
    ip: Mapped[str | None] = mapped_column(INET)
    request_id: Mapped[str | None]
    module: Mapped[str]
    entity_type: Mapped[str]
    entity_id: Mapped[uuid.UUID | None]
    action: Mapped[str]       # create, update, approve, issue, cancel, reverse, publish, view_sensitive, download...
    old_values: Mapped[dict | None]
    new_values: Mapped[dict | None]
    reason: Mapped[str | None]
    related_refs: Mapped[dict | None]

    __table_args__ = (
        Index("ix_activity_entity", "entity_type", "entity_id", text("occurred_at DESC")),
        Index("ix_activity_actor", "actor_user_id", text("occurred_at DESC")),
    )
