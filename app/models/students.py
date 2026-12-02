"""Student registration forms (one link per college / batch / bootcamp), submissions and certificates.

Every submission gets a registration ID FYN-<yy>-<serial> (serial restarts at 2801 every year). The same ID
becomes the certificate number once an admin approves it; only approved certificates verify publicly.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import Index, text

from app.models.base import Audited, Base, Mapped, UUIDPk, check_in, fk, mapped_column, user_fk

FORM_PURPOSES = ("workshop", "event", "program", "bootcamp", "internship", "other")
CERT_TYPES = ("participation", "completion", "merit", "excellence", "internship")


class RegForm(Audited, Base):
    __tablename__ = "reg_forms"

    title: Mapped[str]                                   # e.g. "Workshop – NEC college"
    purpose: Mapped[str] = mapped_column(server_default="workshop")
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id")
    college_name: Mapped[str | None]
    logo_file_id: Mapped[uuid.UUID | None] = fk("files.id")   # shown on the certificate verify page
    intro: Mapped[str | None]
    token: Mapped[str] = mapped_column(unique=True)
    status: Mapped[str] = mapped_column(server_default="open")
    closes_on: Mapped[date | None]
    fields: Mapped[list] = mapped_column(server_default=text("'[]'::jsonb"))   # [{key,label,type,required,options}]
    # certificate defaults (editable per certificate too)
    event_name: Mapped[str | None]
    event_start: Mapped[date | None]
    event_end: Mapped[date | None]
    department: Mapped[str | None]
    cert_type: Mapped[str] = mapped_column(server_default="participation")

    __table_args__ = (
        check_in("purpose", *FORM_PURPOSES),
        check_in("status", "open", "closed"),
        check_in("cert_type", *CERT_TYPES),
    )


class RegSubmission(UUIDPk, Base):
    __tablename__ = "reg_submissions"

    form_id: Mapped[uuid.UUID] = fk("reg_forms.id", index=True)
    reg_no: Mapped[str] = mapped_column(unique=True)          # FYN-26-2801
    full_name: Mapped[str]
    email: Mapped[str | None]
    phone: Mapped[str | None]
    data: Mapped[dict] = mapped_column(server_default=text("'{}'::jsonb"))     # every answer, files as file ids
    status: Mapped[str] = mapped_column(server_default="pending")
    review_note: Mapped[str | None]
    reviewed_by: Mapped[uuid.UUID | None] = user_fk()
    reviewed_at: Mapped[datetime | None]
    submitted_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (check_in("status", "pending", "approved", "rejected"),)


class Certificate(UUIDPk, Base):
    __tablename__ = "certificates"

    cert_no: Mapped[str] = mapped_column(unique=True)          # = the registration ID
    submission_id: Mapped[uuid.UUID | None] = fk("reg_submissions.id", unique=True)
    form_id: Mapped[uuid.UUID | None] = fk("reg_forms.id")
    student_name: Mapped[str]
    event_name: Mapped[str]
    event_start: Mapped[date | None]
    event_end: Mapped[date | None]
    department: Mapped[str | None]
    cert_type: Mapped[str] = mapped_column(server_default="participation")
    issue_date: Mapped[date]
    status: Mapped[str] = mapped_column(server_default="valid")
    revoke_reason: Mapped[str | None]
    issued_by: Mapped[uuid.UUID | None] = user_fk()
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    # certificate email (Students → form → Send certificates)
    email_status: Mapped[str] = mapped_column(server_default="not_sent")
    email_error: Mapped[str | None]
    emailed_at: Mapped[datetime | None]
    email_to: Mapped[str | None]
    send_account_id: Mapped[uuid.UUID | None] = fk("mail_accounts.id")   # account chosen for the queued send
    queued_at: Mapped[datetime | None]

    __table_args__ = (
        check_in("status", "valid", "revoked"),
        check_in("email_status", "not_sent", "queued", "sending", "sent", "failed"),
        check_in("cert_type", *CERT_TYPES),
        Index("ix_certificates_form", "form_id"),
        Index("ix_certificates_email_status", "form_id", "email_status"),
    )


CERT_EMAIL_STATUSES = ("not_sent", "queued", "sending", "sent", "failed")


class CertTemplate(Audited, Base):
    """The admin's own certificate design (a PDF with blank space for the name and the certificate ID) and where
    those two texts go. layout = {"name": {x, y, size, font, bold, italic, color, align, upper, max_w}, "code": {…}}
    with x / y as fractions of the page width / height from the top-left corner (y = text baseline)."""
    __tablename__ = "cert_templates"

    form_id: Mapped[uuid.UUID] = fk("reg_forms.id", unique=True)
    file_id: Mapped[uuid.UUID] = fk("files.id")                # the uploaded PDF
    preview_file_id: Mapped[uuid.UUID | None] = fk("files.id")  # PNG of page 1 for the editor
    page_w: Mapped[float]                                     # PDF points
    page_h: Mapped[float]
    layout: Mapped[dict] = mapped_column(server_default=text("'{}'::jsonb"))
    email_subject: Mapped[str | None]
    email_message: Mapped[str | None]
