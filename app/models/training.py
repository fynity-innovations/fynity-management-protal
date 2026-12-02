from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import UniqueConstraint, true

from app.models.base import Base, CreatedAt, CreatedBy, Mapped, UUIDPk, check_in, fk, mapped_column, money


class Course(UUIDPk, CreatedAt, CreatedBy, Base):
    __tablename__ = "courses"

    title: Mapped[str]
    skill_id: Mapped[uuid.UUID | None] = fk("skills.id")
    description: Mapped[str | None]
    duration_hours: Mapped[Decimal | None] = money(6, 1)
    audience: Mapped[str] = mapped_column(server_default="internal")
    is_active: Mapped[bool] = mapped_column(server_default=true())

    __table_args__ = (check_in("audience", "internal", "client"),)


class TrainingBatch(UUIDPk, CreatedAt, CreatedBy, Base):
    __tablename__ = "training_batches"

    course_id: Mapped[uuid.UUID] = fk("courses.id")
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id")
    trainer_id: Mapped[uuid.UUID | None] = fk("employees.id")
    start_date: Mapped[date | None]
    end_date: Mapped[date | None]
    status: Mapped[str] = mapped_column(server_default="upcoming")

    __table_args__ = (check_in("status", "upcoming", "active", "completed", "cancelled"),)


class TrainingEnrollment(UUIDPk, Base):
    __tablename__ = "training_enrollments"

    batch_id: Mapped[uuid.UUID] = fk("training_batches.id")
    employee_id: Mapped[uuid.UUID] = fk("employees.id")
    status: Mapped[str] = mapped_column(server_default="enrolled")
    attendance_pct: Mapped[Decimal | None] = money(5, 2)
    assessment_score: Mapped[Decimal | None] = money(6, 2)
    completed_on: Mapped[date | None]
    certificate_file_id: Mapped[uuid.UUID | None] = fk("files.id")

    __table_args__ = (
        check_in("status", "enrolled", "in_progress", "completed", "dropped"),
        UniqueConstraint("batch_id", "employee_id", name="uq_training_enrollments_batch_employee"),
    )
