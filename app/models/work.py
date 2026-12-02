"""Tasks, attendance and leave."""
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Index, PrimaryKeyConstraint, SmallInteger, UniqueConstraint, false, text, true

from app.models.base import (Audited, Base, CreatedAt, Mapped, SoftDelete, UUIDPk, check_in, fk, mapped_column,
                             money, user_fk)


class Task(Audited, SoftDelete, Base):
    __tablename__ = "tasks"

    title: Mapped[str]
    description: Mapped[str | None]
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id")
    priority: Mapped[str] = mapped_column(server_default="medium")
    start_date: Mapped[date | None]
    due_date: Mapped[date | None]
    status: Mapped[str] = mapped_column(server_default="todo")
    progress_pct: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    completed_at: Mapped[datetime | None]
    archived_at: Mapped[datetime | None]

    __table_args__ = (
        check_in("priority", "low", "medium", "high", "urgent"),
        check_in("status", "todo", "in_progress", "under_review", "completed", "on_hold"),
        CheckConstraint("progress_pct BETWEEN 0 AND 100", name="progress_range"),
    )


class TaskAssignee(Base):
    __tablename__ = "task_assignees"

    task_id: Mapped[uuid.UUID] = fk("tasks.id")
    employee_id: Mapped[uuid.UUID] = fk("employees.id")

    __table_args__ = (PrimaryKeyConstraint("task_id", "employee_id"),)


class TaskUserAssignee(Base):
    """Tasks assigned to an admin (admins may have no employee record)."""
    __tablename__ = "task_user_assignees"

    task_id: Mapped[uuid.UUID] = fk("tasks.id")
    user_id: Mapped[uuid.UUID] = fk("users.id")

    __table_args__ = (PrimaryKeyConstraint("task_id", "user_id"),)


class TaskComment(UUIDPk, CreatedAt, Base):
    __tablename__ = "task_comments"

    task_id: Mapped[uuid.UUID] = fk("tasks.id")
    user_id: Mapped[uuid.UUID] = user_fk()
    body: Mapped[str]


class Attendance(UUIDPk, Base):
    """One row per employee per day = one working-day record.

    Trainers submit their day (status + work details) → admin approves / rejects / edits. Every change is
    written to attendance_history, so the full trail of submitted, edited and approved values is kept.
    """
    __tablename__ = "attendance"

    employee_id: Mapped[uuid.UUID] = fk("employees.id")
    work_date: Mapped[date]
    check_in: Mapped[datetime | None]
    check_out: Mapped[datetime | None]
    work_minutes: Mapped[int | None]
    status: Mapped[str]
    source: Mapped[str] = mapped_column(server_default="web")
    note: Mapped[str | None]
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id")   # workshop / project worked on
    work_summary: Mapped[str | None]                                  # what was done that day
    approval_status: Mapped[str] = mapped_column(server_default="approved")
    submitted_at: Mapped[datetime | None]
    approved_by: Mapped[uuid.UUID | None] = user_fk()
    approved_at: Mapped[datetime | None]
    review_note: Mapped[str | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"), onupdate=text("now()"))
    updated_by: Mapped[uuid.UUID | None] = user_fk()

    __table_args__ = (
        check_in("status", "present", "absent", "half_day", "wfh", "on_duty", "leave"),
        check_in("source", "web", "admin", "import"),
        check_in("approval_status", "submitted", "approved", "rejected"),
        UniqueConstraint("employee_id", "work_date", name="uq_attendance_employee_date"),
    )


class AttendanceHistory(UUIDPk, CreatedAt, Base):
    """Append-only trail of every working-day change (submitted / edited / approved / rejected / corrections)."""
    __tablename__ = "attendance_history"

    attendance_id: Mapped[uuid.UUID | None] = fk("attendance.id", index=True)
    employee_id: Mapped[uuid.UUID] = fk("employees.id", index=True)
    work_date: Mapped[date]
    action: Mapped[str]
    old_values: Mapped[dict | None]
    new_values: Mapped[dict | None]
    note: Mapped[str | None]
    actor_user_id: Mapped[uuid.UUID | None] = user_fk()

    __table_args__ = (
        check_in("action", "submitted", "resubmitted", "edited", "approved", "rejected", "created_by_admin",
                 "correction_requested", "correction_approved", "correction_rejected"),
    )


class AttendanceCorrection(UUIDPk, CreatedAt, Base):
    """A trainer asks to change an already-reviewed day; an admin approves (applies it) or rejects."""
    __tablename__ = "attendance_corrections"

    attendance_id: Mapped[uuid.UUID | None] = fk("attendance.id")
    employee_id: Mapped[uuid.UUID] = fk("employees.id", index=True)
    work_date: Mapped[date]
    requested_status: Mapped[str]
    requested_summary: Mapped[str | None]
    requested_engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id")
    reason: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="pending")
    requested_by: Mapped[uuid.UUID] = user_fk()
    reviewed_by: Mapped[uuid.UUID | None] = user_fk()
    reviewed_at: Mapped[datetime | None]
    review_note: Mapped[str | None]

    __table_args__ = (
        check_in("status", "pending", "approved", "rejected", "cancelled"),
        check_in("requested_status", "present", "absent", "half_day", "wfh", "on_duty", "leave"),
        Index("ux_att_correction_open", "employee_id", "work_date", unique=True,
              postgresql_where=text("status = 'pending'")),
    )


class LeaveType(UUIDPk, Base):
    __tablename__ = "leave_types"

    code: Mapped[str] = mapped_column(unique=True)        # CL, SL, EL, LOP
    name: Mapped[str]
    annual_quota: Mapped[Decimal | None] = money(4, 1)
    is_paid: Mapped[bool] = mapped_column(server_default=true())
    is_active: Mapped[bool] = mapped_column(server_default=true())


class LeaveBalance(Base):
    __tablename__ = "leave_balances"

    employee_id: Mapped[uuid.UUID] = fk("employees.id")
    leave_type_id: Mapped[uuid.UUID] = fk("leave_types.id")
    fy_start_year: Mapped[int] = mapped_column(SmallInteger)    # 2026 = FY 2026-27
    allocated: Mapped[Decimal] = money(4, 1, server_default="0")
    used: Mapped[Decimal] = money(4, 1, server_default="0")

    __table_args__ = (PrimaryKeyConstraint("employee_id", "leave_type_id", "fy_start_year"),)


class LeaveRequest(UUIDPk, CreatedAt, Base):
    __tablename__ = "leave_requests"

    employee_id: Mapped[uuid.UUID] = fk("employees.id")
    leave_type_id: Mapped[uuid.UUID] = fk("leave_types.id")
    start_date: Mapped[date]
    end_date: Mapped[date]
    half_day: Mapped[bool] = mapped_column(server_default=false())
    days: Mapped[Decimal] = money(4, 1)
    reason: Mapped[str | None]
    document_file_id: Mapped[uuid.UUID | None] = fk("files.id")
    status: Mapped[str] = mapped_column(server_default="pending")
    reviewed_by: Mapped[uuid.UUID | None] = user_fk()
    reviewed_at: Mapped[datetime | None]
    review_note: Mapped[str | None]

    __table_args__ = (
        check_in("status", "pending", "approved", "rejected", "cancelled"),
        CheckConstraint("end_date >= start_date", name="date_order"),
    )
