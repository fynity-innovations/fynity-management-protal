"""Employees/trainers, their sensitive data (encrypted), and onboarding."""
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Index, PrimaryKeyConstraint, SmallInteger, text, true
from sqlalchemy.dialects.postgresql import CITEXT
from sqlalchemy.orm import relationship

from app.models.base import (Audited, Base, CreatedAt, CreatedBy, Mapped, SoftDelete, UUIDPk, check_in, fk,
                             mapped_column, money, user_fk)


class Employee(Audited, SoftDelete, Base):
    __tablename__ = "employees"

    employee_code: Mapped[str] = mapped_column(unique=True)       # FYN112827
    user_id: Mapped[uuid.UUID | None] = user_fk(unique=True)      # portal login (NULL = no access)
    full_name: Mapped[str]
    name_as_pan: Mapped[str | None]
    name_as_aadhaar: Mapped[str | None]
    email: Mapped[str] = mapped_column(CITEXT, unique=True)
    phone: Mapped[str | None]
    alt_phone: Mapped[str | None]
    date_of_birth: Mapped[date | None]
    gender: Mapped[str | None]
    blood_group: Mapped[str | None]
    photo_file_id: Mapped[uuid.UUID | None] = fk("files.id")
    current_address: Mapped[str | None]
    permanent_address: Mapped[str | None]
    employee_type: Mapped[str]
    designation: Mapped[str | None]
    department: Mapped[str | None]
    employment_type: Mapped[str | None]
    work_location: Mapped[str | None]                              # printed on payslip
    joining_date: Mapped[date | None]                              # start date (set by admin on approval)
    expected_end_date: Mapped[date | None]                         # contract / training end (admin)
    probation_months: Mapped[int | None] = mapped_column(SmallInteger)
    reporting_manager_id: Mapped[uuid.UUID | None] = fk("employees.id")
    status: Mapped[str] = mapped_column(server_default="active")
    exit_date: Mapped[date | None]
    exit_reason: Mapped[str | None]
    experience_years: Mapped[Decimal | None] = money(4, 1)
    previous_company: Mapped[str | None]
    previous_role: Mapped[str | None]                             # role & designation before Fynity
    github_url: Mapped[str | None]
    linkedin_url: Mapped[str | None]
    portfolio_url: Mapped[str | None]
    archived_at: Mapped[datetime | None]

    user = relationship("User", foreign_keys=[user_id])

    __table_args__ = (
        check_in("employee_type", "employee", "trainer", "consultant", "intern", "founder"),
        check_in("employment_type", "full_time", "part_time", "contract", "freelance", "internship"),
        check_in("status", "active", "inactive", "resigned", "terminated"),
    )


class EmployeeIdentity(Base):
    """Aadhaar / PAN — encrypted. Decrypt only via services (access is audit-logged)."""
    __tablename__ = "employee_identity"

    employee_id: Mapped[uuid.UUID] = fk("employees.id", primary_key=True)
    aadhaar_enc: Mapped[bytes | None]
    aadhaar_last4: Mapped[str | None]
    pan_enc: Mapped[bytes | None]
    pan_masked: Mapped[str | None]
    other_id_type: Mapped[str | None]
    other_id_enc: Mapped[bytes | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"), onupdate=text("now()"))
    updated_by: Mapped[uuid.UUID | None] = user_fk()


class EmployeeBankAccount(UUIDPk, CreatedAt, CreatedBy, SoftDelete, Base):
    __tablename__ = "employee_bank_accounts"

    employee_id: Mapped[uuid.UUID] = fk("employees.id")
    account_holder: Mapped[str]
    bank_name: Mapped[str]
    branch: Mapped[str | None]
    account_no_enc: Mapped[bytes]
    account_last4: Mapped[str]
    ifsc: Mapped[str]
    is_primary: Mapped[bool] = mapped_column(server_default=true())

    __table_args__ = (
        Index("ux_emp_bank_primary", "employee_id", unique=True,
              postgresql_where=text("is_primary AND deleted_at IS NULL")),
    )


class EmployeeEmergencyContact(UUIDPk, Base):
    __tablename__ = "employee_emergency_contacts"

    employee_id: Mapped[uuid.UUID] = fk("employees.id")
    name: Mapped[str]
    relationship: Mapped[str | None]
    phone: Mapped[str]
    alt_phone: Mapped[str | None]
    address: Mapped[str | None]


class EmployeeEducation(UUIDPk, Base):
    __tablename__ = "employee_education"

    employee_id: Mapped[uuid.UUID] = fk("employees.id")
    degree: Mapped[str]
    specialization: Mapped[str | None]
    college: Mapped[str | None]
    university: Mapped[str | None]
    passing_year: Mapped[int | None] = mapped_column(SmallInteger)
    score: Mapped[Decimal | None] = money(5, 2)
    score_type: Mapped[str | None]

    __table_args__ = (check_in("score_type", "cgpa", "percentage"),)


class EmployeeExperience(UUIDPk, Base):
    __tablename__ = "employee_experience"

    employee_id: Mapped[uuid.UUID] = fk("employees.id")
    company: Mapped[str]
    role: Mapped[str | None]
    from_date: Mapped[date | None]
    to_date: Mapped[date | None]
    description: Mapped[str | None]


class EmployeeSkill(Base):
    __tablename__ = "employee_skills"

    employee_id: Mapped[uuid.UUID] = fk("employees.id")
    skill_id: Mapped[uuid.UUID] = fk("skills.id")
    kind: Mapped[str] = mapped_column(server_default="technical")
    level: Mapped[int | None] = mapped_column(SmallInteger)

    __table_args__ = (
        PrimaryKeyConstraint("employee_id", "skill_id"),
        check_in("kind", "technical", "soft"),
        CheckConstraint("level BETWEEN 1 AND 5", name="level_range"),
    )


class EmploymentHistory(UUIDPk, CreatedAt, CreatedBy, Base):
    """Designation / department / status / salary-revision changes."""
    __tablename__ = "employment_history"

    employee_id: Mapped[uuid.UUID] = fk("employees.id")
    change_type: Mapped[str]
    effective_date: Mapped[date]
    old_values: Mapped[dict | None]
    new_values: Mapped[dict | None]
    reason: Mapped[str | None]

    __table_args__ = (
        check_in("change_type", "joined", "designation", "department", "employment_type", "salary_revision",
                 "status", "exit", "manager"),
    )


# ------------------------------------------------------------------ onboarding

class RegistrationInvite(UUIDPk, CreatedAt, Base):
    __tablename__ = "registration_invites"

    token_hash: Mapped[str] = mapped_column(unique=True)
    email: Mapped[str | None] = mapped_column(CITEXT)         # optional: lock invite to one email
    full_name: Mapped[str | None]                             # who it was sent to (pre-fills their form)
    employee_type: Mapped[str | None]                         # optional now — admin sets the role on approval
    max_uses: Mapped[int] = mapped_column(server_default="1")
    use_count: Mapped[int] = mapped_column(server_default="0")
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    created_by: Mapped[uuid.UUID] = user_fk()

    __table_args__ = (
        check_in("employee_type", "employee", "trainer", "consultant", "intern"),
        CheckConstraint("use_count <= max_uses", name="use_limit"),
    )


class EmployeeApplication(UUIDPk, Base):
    """Staging record. Approval = UPDATE ... WHERE status='pending_approval' (only one admin can win)."""
    __tablename__ = "employee_applications"

    invite_id: Mapped[uuid.UUID | None] = fk("registration_invites.id")   # NULL = public sign-up
    email: Mapped[str] = mapped_column(CITEXT)
    email_verified_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(server_default="draft")
    form_data: Mapped[dict] = mapped_column(server_default=text("'{}'::jsonb"))
    sensitive_enc: Mapped[bytes | None]                       # encrypted JSON: aadhaar, pan, bank account
    declaration_accepted_at: Mapped[datetime | None]
    submitted_at: Mapped[datetime | None]
    reviewed_by: Mapped[uuid.UUID | None] = user_fk()
    reviewed_at: Mapped[datetime | None]
    rejection_reason: Mapped[str | None]
    employee_id: Mapped[uuid.UUID | None] = fk("employees.id", unique=True)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"), onupdate=text("now()"))

    __table_args__ = (
        check_in("status", "draft", "pending_approval", "approved", "rejected", "withdrawn"),
        Index("ux_app_email_live", "email", unique=True,
              postgresql_where=text("status IN ('draft', 'pending_approval')")),
    )
