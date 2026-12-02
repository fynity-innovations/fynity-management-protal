"""Emails sent from the portal (invoices, payslips, welcome / agreement mails …) and feedback forms."""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import CheckConstraint, Index, false, text, true

from app.models.base import (Audited, Base, CreatedAt, Mapped, UUIDPk, check_in, fk, mapped_column, user_fk)

EMAIL_KINDS = ("invoice", "payslip", "welcome", "agreement", "feedback", "custom", "invite", "registration",
               "certificate", "task", "meeting", "assignment", "notification", "reminder", "account")
EMAIL_STATUSES = ("sent", "failed", "skipped")


class MailAccount(Audited, Base):
    """A sending account (Brevo SMTP). Each has its own daily limit; the portal picks one with quota left."""
    __tablename__ = "mail_accounts"

    label: Mapped[str]                                        # "Main – hello@…"
    from_name: Mapped[str]
    from_email: Mapped[str] = mapped_column(unique=True)
    smtp_host: Mapped[str] = mapped_column(server_default="smtp-relay.brevo.com")
    smtp_port: Mapped[int] = mapped_column(server_default="587")
    smtp_username: Mapped[str]
    smtp_password_enc: Mapped[bytes | None]                  # Fernet-encrypted SMTP key
    daily_limit: Mapped[int] = mapped_column(server_default="300")
    is_default: Mapped[bool] = mapped_column(server_default=false())
    is_active: Mapped[bool] = mapped_column(server_default=true())

    __table_args__ = (
        CheckConstraint("daily_limit > 0", name="daily_limit_positive"),
        Index("ux_mail_accounts_default", "is_default", unique=True, postgresql_where=text("is_default")),
    )


class MailRule(Base):
    """On / off switch for one category of automatic email (see services/outbox.CATEGORIES)."""
    __tablename__ = "mail_rules"

    code: Mapped[str] = mapped_column(primary_key=True)
    enabled: Mapped[bool] = mapped_column(server_default=true())
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"), onupdate=text("now()"))
    updated_by: Mapped[uuid.UUID | None] = user_fk()


class EmailLog(UUIDPk, Base):
    """One email sent (or attempted, or skipped because its category is off), linked to the records it is about."""
    __tablename__ = "email_messages"

    kind: Mapped[str] = mapped_column(server_default="custom")
    trigger: Mapped[str] = mapped_column(server_default="manual")      # manual = an admin pressed Send
    category: Mapped[str | None]                                       # automatic-email category
    account_id: Mapped[uuid.UUID | None] = fk("mail_accounts.id")
    from_addr: Mapped[str | None]
    to_addr: Mapped[str]
    cc: Mapped[str | None]
    subject: Mapped[str]
    message: Mapped[str]
    attachments: Mapped[list] = mapped_column(server_default=text("'[]'::jsonb"))   # [{"name":…, "size":…}]
    status: Mapped[str] = mapped_column(server_default="sent")
    error: Mapped[str | None]
    client_id: Mapped[uuid.UUID | None] = fk("clients.id")
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id")
    employee_id: Mapped[uuid.UUID | None] = fk("employees.id")
    invoice_id: Mapped[uuid.UUID | None] = fk("invoices.id")
    payslip_id: Mapped[uuid.UUID | None] = fk("payslips.id")
    certificate_id: Mapped[uuid.UUID | None] = fk("certificates.id", index=True)
    ack_requested: Mapped[bool] = mapped_column(server_default=false())
    ack_token: Mapped[str | None] = mapped_column(unique=True)
    acknowledged_at: Mapped[datetime | None]
    sent_by: Mapped[uuid.UUID | None] = user_fk()
    sent_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (
        check_in("kind", *EMAIL_KINDS),
        check_in("status", *EMAIL_STATUSES),
        check_in("trigger", "manual", "auto"),
        Index("ix_email_messages_sent_at", "sent_at"),
        Index("ix_email_messages_account_day", "account_id", "sent_at"),
        Index("ix_email_messages_client", "client_id"),
        Index("ix_email_messages_engagement", "engagement_id"),
        Index("ix_email_messages_employee", "employee_id"),
    )


FEEDBACK_TARGETS = ("trainer", "workshop", "program", "project", "event", "company")
FEEDBACK_AUDIENCES = ("students", "clients", "trainers", "staff", "others")
QUESTION_KINDS = ("rating", "scale10", "text", "paragraph", "choice", "checkboxes", "yesno")


class FeedbackForm(Audited, Base):
    __tablename__ = "feedback_forms"

    title: Mapped[str]
    intro: Mapped[str | None]
    target_type: Mapped[str]
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id")
    employee_id: Mapped[uuid.UUID | None] = fk("employees.id")       # trainer the feedback is about
    audience: Mapped[str] = mapped_column(server_default="students")
    status: Mapped[str] = mapped_column(server_default="open")
    token: Mapped[str] = mapped_column(unique=True)
    identity: Mapped[str] = mapped_column(server_default="optional")  # anonymous / optional / required
    closes_on: Mapped[date | None]
    thank_you: Mapped[str | None]

    __table_args__ = (
        check_in("target_type", *FEEDBACK_TARGETS),
        check_in("audience", *FEEDBACK_AUDIENCES),
        check_in("status", "draft", "open", "closed"),
        check_in("identity", "anonymous", "optional", "required"),
    )


class FeedbackQuestion(UUIDPk, Base):
    __tablename__ = "feedback_questions"

    form_id: Mapped[uuid.UUID] = fk("feedback_forms.id", index=True)
    position: Mapped[int] = mapped_column(server_default="0")
    kind: Mapped[str]
    label: Mapped[str]
    help: Mapped[str | None]
    required: Mapped[bool] = mapped_column(server_default=false())
    options: Mapped[list] = mapped_column(server_default=text("'[]'::jsonb"))
    is_overall: Mapped[bool] = mapped_column(server_default=false())    # the headline rating that gets shared
    archived_at: Mapped[datetime | None]                                 # removed after answers came in

    __table_args__ = (check_in("kind", *QUESTION_KINDS),)


class FeedbackResponse(UUIDPk, Base):
    __tablename__ = "feedback_responses"

    form_id: Mapped[uuid.UUID] = fk("feedback_forms.id", index=True)
    name: Mapped[str | None]
    email: Mapped[str | None]
    answers: Mapped[dict] = mapped_column(server_default=text("'{}'::jsonb"))   # {question_id: value}
    ip_hash: Mapped[str | None]
    submitted_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class FeedbackShare(UUIDPk, CreatedAt, Base):
    """An admin-approved summary (overall ratings + a note) shared with an employee / trainer."""
    __tablename__ = "feedback_shares"

    form_id: Mapped[uuid.UUID] = fk("feedback_forms.id")
    employee_id: Mapped[uuid.UUID] = fk("employees.id", index=True)
    note: Mapped[str | None]
    shared_by: Mapped[uuid.UUID | None] = user_fk()
    revoked_at: Mapped[datetime | None]

    __table_args__ = (
        Index("ux_feedback_share_active", "form_id", "employee_id", unique=True,
              postgresql_where=text("revoked_at IS NULL")),
    )
