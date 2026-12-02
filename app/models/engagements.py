"""Projects, workshops, programs and events share one table (type column).

Received / pending amounts are never stored — see views v_payment_phase_status and v_engagement_financials.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CHAR, CheckConstraint, Computed, Index, PrimaryKeyConstraint, SmallInteger, UniqueConstraint, false, text
from sqlalchemy.orm import relationship

from app.models.base import (Audited, Base, CreatedAt, CreatedBy, Mapped, SoftDelete, UUIDPk, check_in, fk,
                             mapped_column, money)

ENGAGEMENT_TYPES = ("project", "workshop", "program", "event")
DELIVERY_MODES = ("online", "offline", "hybrid")


class Engagement(Audited, SoftDelete, Base):
    __tablename__ = "engagements"

    code: Mapped[str] = mapped_column(unique=True)            # PR-26001 / WS-26001 / CL-26001 / ET-26001
    type: Mapped[str]
    title: Mapped[str]
    description: Mapped[str | None]
    category: Mapped[str | None]
    client_id: Mapped[uuid.UUID | None] = fk("clients.id", index=True)
    primary_contact_id: Mapped[uuid.UUID | None] = fk("client_contacts.id")
    coordinator_id: Mapped[uuid.UUID | None] = fk("employees.id")
    start_date: Mapped[date | None]
    end_date: Mapped[date | None]
    actual_end_date: Mapped[date | None]
    duration_days: Mapped[int | None] = mapped_column(Computed("end_date - start_date + 1"))
    status: Mapped[str] = mapped_column(server_default="upcoming")
    delivery_mode: Mapped[str | None]
    location: Mapped[str | None]
    participant_count: Mapped[int | None]
    contract_value: Mapped[Decimal] = mapped_column(server_default="0")
    expected_revenue: Mapped[Decimal | None]
    currency: Mapped[str] = mapped_column(CHAR(3), server_default="INR")
    tax_rate_id: Mapped[uuid.UUID | None] = fk("tax_rates.id")
    tax_notes: Mapped[str | None]
    progress_pct: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    current_stage: Mapped[str | None]
    image_file_id: Mapped[uuid.UUID | None] = fk("files.id")
    notes: Mapped[str | None]
    archived_at: Mapped[datetime | None]

    client = relationship("Client")
    sections: Mapped[list["WorkshopSection"]] = relationship(back_populates="engagement",
                                                             order_by="WorkshopSection.sort_order")
    phases: Mapped[list["PaymentPhase"]] = relationship(back_populates="engagement", order_by="PaymentPhase.seq")

    __table_args__ = (
        check_in("type", *ENGAGEMENT_TYPES),
        check_in("status", "draft", "upcoming", "active", "on_hold", "completed", "cancelled"),
        check_in("delivery_mode", *DELIVERY_MODES),
        CheckConstraint("contract_value >= 0", name="contract_value_non_negative"),
        CheckConstraint("progress_pct BETWEEN 0 AND 100", name="progress_range"),
        CheckConstraint("end_date IS NULL OR start_date IS NULL OR end_date >= start_date", name="date_order"),
        Index("ix_engagements_type_status", "type", "status", postgresql_where=text("deleted_at IS NULL")),
    )


class WorkshopDetails(Base):
    """Workshop-only fields (1:1 with engagements of type 'workshop')."""
    __tablename__ = "workshop_details"

    engagement_id: Mapped[uuid.UUID] = fk("engagements.id", primary_key=True)
    per_student_cost: Mapped[Decimal | None] = money(12, 2)
    certificate_status: Mapped[str] = mapped_column(server_default="not_started")
    certificates_sent_on: Mapped[date | None]
    ack_received: Mapped[bool] = mapped_column(server_default=false())
    ack_file_id: Mapped[uuid.UUID | None] = fk("files.id")       # acknowledgement screenshot

    __table_args__ = (check_in("certificate_status", "not_started", "generated", "sent", "acknowledged"),)


class WorkshopSection(Audited, SoftDelete, Base):
    """Sections of a workshop (e.g. CSE III Yr 60 students Python & AI) or centres of a program
    (e.g. Aarohan fellowship → YTC Chintapalli, YTC Pedhabayalu, Araku Valley), each with its own budget."""
    __tablename__ = "workshop_sections"

    engagement_id: Mapped[uuid.UUID] = fk("engagements.id")
    title: Mapped[str]
    location: Mapped[str | None]                              # campus / centre address (programs)
    description: Mapped[str | None]
    branch: Mapped[str | None]
    academic_year: Mapped[str | None]
    student_count: Mapped[int] = mapped_column(server_default="0")
    trainer_id: Mapped[uuid.UUID | None] = fk("employees.id")
    start_date: Mapped[date | None]
    end_date: Mapped[date | None]
    duration_days: Mapped[int | None] = mapped_column(Computed("end_date - start_date + 1"))
    budget: Mapped[Decimal] = mapped_column(server_default="0")
    per_student_cost: Mapped[Decimal | None] = money(12, 2)
    delivery_mode: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="upcoming")
    sort_order: Mapped[int] = mapped_column(server_default="0")

    engagement: Mapped[Engagement] = relationship(back_populates="sections")

    __table_args__ = (
        check_in("delivery_mode", *DELIVERY_MODES),
        check_in("status", "upcoming", "active", "on_hold", "completed", "cancelled"),
        CheckConstraint("student_count >= 0", name="student_count_non_negative"),
        Index("ix_ws_sections_eng", "engagement_id", postgresql_where=text("deleted_at IS NULL")),
    )


class WorkshopSectionSkill(Base):
    __tablename__ = "workshop_section_skills"

    section_id: Mapped[uuid.UUID] = fk("workshop_sections.id")
    skill_id: Mapped[uuid.UUID] = fk("skills.id")

    __table_args__ = (PrimaryKeyConstraint("section_id", "skill_id"),)


class EngagementMember(UUIDPk, CreatedAt, CreatedBy, Base):
    __tablename__ = "engagement_members"

    engagement_id: Mapped[uuid.UUID] = fk("engagements.id")
    employee_id: Mapped[uuid.UUID] = fk("employees.id")
    section_id: Mapped[uuid.UUID | None] = fk("workshop_sections.id")
    role: Mapped[str]
    responsibilities: Mapped[str | None]
    agreed_fee: Mapped[Decimal | None] = money(12, 2)         # trainer fee if applicable
    assigned_from: Mapped[date | None]
    assigned_to: Mapped[date | None]
    removed_at: Mapped[datetime | None]

    __table_args__ = (
        check_in("role", "manager", "coordinator", "trainer", "member"),
        # same person can't be added twice to the same engagement/section (NULL section counts as a value)
        Index("ux_eng_member", "engagement_id", "employee_id", "section_id", unique=True,
              postgresql_nulls_not_distinct=True, postgresql_where=text("removed_at IS NULL")),
        Index("ix_eng_members_employee", "employee_id", postgresql_where=text("removed_at IS NULL")),
    )


class EngagementUpdate(UUIDPk, CreatedAt, CreatedBy, Base):
    __tablename__ = "engagement_updates"

    engagement_id: Mapped[uuid.UUID] = fk("engagements.id")
    progress_pct: Mapped[int | None] = mapped_column(SmallInteger)
    stage: Mapped[str | None]
    description: Mapped[str]
    update_date: Mapped[date] = mapped_column(server_default=text("CURRENT_DATE"))

    __table_args__ = (CheckConstraint("progress_pct BETWEEN 0 AND 100", name="progress_range"),)


class PaymentPhase(Audited, Base):
    """Expected instalment. Actual money lives in receipts / receipt_allocations."""
    __tablename__ = "payment_phases"

    engagement_id: Mapped[uuid.UUID] = fk("engagements.id")
    seq: Mapped[int] = mapped_column(SmallInteger)
    name: Mapped[str]
    expected_amount: Mapped[Decimal]
    expected_date: Mapped[date | None]
    notes: Mapped[str | None]
    section_id: Mapped[uuid.UUID | None] = fk("workshop_sections.id")   # centre / section this instalment is for
    is_cancelled: Mapped[bool] = mapped_column(server_default=false())
    cancel_reason: Mapped[str | None]

    engagement: Mapped[Engagement] = relationship(back_populates="phases")

    __table_args__ = (
        UniqueConstraint("engagement_id", "seq", name="uq_payment_phases_engagement_seq"),
        CheckConstraint("expected_amount >= 0", name="expected_non_negative"),
    )
