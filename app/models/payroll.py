"""Salary structures (history) and payslips (immutable snapshots once published)."""
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Index, PrimaryKeyConstraint, SmallInteger, UniqueConstraint, false, text, true
from sqlalchemy.orm import relationship

from app.models.base import Audited, Base, CreatedAt, CreatedBy, Mapped, UUIDPk, check_in, fk, mapped_column, money, user_fk


class SalaryComponent(Base):
    __tablename__ = "salary_components"

    code: Mapped[str] = mapped_column(primary_key=True)      # SALARY, OTHER_EXP, TDS, PT, ...
    name: Mapped[str]
    kind: Mapped[str]
    is_statutory: Mapped[bool] = mapped_column(server_default=false())
    sort_order: Mapped[int] = mapped_column(server_default="0")
    is_active: Mapped[bool] = mapped_column(server_default=true())

    __table_args__ = (check_in("kind", "earning", "deduction"),)


class SalaryStructure(UUIDPk, CreatedAt, CreatedBy, Base):
    """A new row per revision. Never edit a past row."""
    __tablename__ = "salary_structures"

    employee_id: Mapped[uuid.UUID] = fk("employees.id")
    effective_from: Mapped[date]
    effective_to: Mapped[date | None]
    ctc_annual: Mapped[Decimal | None]
    reason: Mapped[str | None]

    lines: Mapped[list["SalaryStructureLine"]] = relationship()

    __table_args__ = (UniqueConstraint("employee_id", "effective_from", name="uq_salary_structures_emp_from"),)


class SalaryStructureLine(Base):
    __tablename__ = "salary_structure_lines"

    structure_id: Mapped[uuid.UUID] = fk("salary_structures.id")
    component_code: Mapped[str] = fk("salary_components.code")
    monthly_amount: Mapped[Decimal] = money(12, 2)

    __table_args__ = (
        PrimaryKeyConstraint("structure_id", "component_code"),
        CheckConstraint("monthly_amount >= 0", name="amount_non_negative"),
    )


class PayrollRun(UUIDPk, CreatedAt, CreatedBy, Base):
    __tablename__ = "payroll_runs"

    period_month: Mapped[date] = mapped_column(unique=True)   # first day of month
    status: Mapped[str] = mapped_column(server_default="draft")

    __table_args__ = (
        check_in("status", "draft", "published", "paid"),
        CheckConstraint("extract(day FROM period_month) = 1", name="first_of_month"),
    )


class Payslip(Audited, Base):
    """Frozen at publish: trigger blocks changes to amounts/snapshot afterwards (void and reissue)."""
    __tablename__ = "payslips"

    payslip_no: Mapped[str | None] = mapped_column(unique=True)   # assigned on publish
    employee_id: Mapped[uuid.UUID] = fk("employees.id")
    payroll_run_id: Mapped[uuid.UUID | None] = fk("payroll_runs.id")
    salary_structure_id: Mapped[uuid.UUID | None] = fk("salary_structures.id")
    period_start: Mapped[date]
    period_end: Mapped[date]
    working_days: Mapped[Decimal | None] = money(4, 1)
    paid_days: Mapped[Decimal | None] = money(4, 1)
    lop_days: Mapped[Decimal] = money(4, 1, server_default="0")
    employee_snapshot: Mapped[dict]          # name, code, designation, DOJ, location, bank name/last4, PAN masked
    gross_earnings: Mapped[Decimal] = money(12, 2)
    total_deductions: Mapped[Decimal] = money(12, 2)
    net_pay: Mapped[Decimal] = money(12, 2)
    net_pay_in_words: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="draft")
    published_at: Mapped[datetime | None]
    published_by: Mapped[uuid.UUID | None] = user_fk()
    payment_date: Mapped[date | None]
    bank_account_id: Mapped[uuid.UUID | None] = fk("bank_accounts.id")
    payment_method: Mapped[str | None]
    reference_no: Mapped[str | None]
    pdf_file_id: Mapped[uuid.UUID | None] = fk("files.id")
    void_reason: Mapped[str | None]

    lines: Mapped[list["PayslipLine"]] = relationship(order_by="PayslipLine.seq")

    __table_args__ = (
        check_in("status", "draft", "published", "paid", "void"),
        CheckConstraint("net_pay = gross_earnings - total_deductions", name="net_matches"),
        CheckConstraint("status = 'draft' OR payslip_no IS NOT NULL", name="published_has_number"),
        Index("ux_payslip_emp_period", "employee_id", "period_start", unique=True,
              postgresql_where=text("status <> 'void'")),
    )


class PayslipLine(UUIDPk, Base):
    __tablename__ = "payslip_lines"

    payslip_id: Mapped[uuid.UUID] = fk("payslips.id")
    component_code: Mapped[str] = fk("salary_components.code")
    label: Mapped[str]                       # snapshot of component name
    kind: Mapped[str]
    amount: Mapped[Decimal] = money(12, 2)
    seq: Mapped[int] = mapped_column(SmallInteger)

    __table_args__ = (
        check_in("kind", "earning", "deduction"),
        CheckConstraint("amount >= 0", name="amount_non_negative"),
    )
