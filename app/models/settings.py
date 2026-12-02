from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import CHAR, CheckConstraint, ForeignKey, SmallInteger, UniqueConstraint, false, text, true

from app.models.base import Base, Mapped, UUIDPk, check_in, fk, mapped_column, money, user_fk


class CompanySettings(Base):
    """Single row (id = 1): legal details printed on every document."""
    __tablename__ = "company_settings"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, server_default="1")
    legal_name: Mapped[str]
    display_name: Mapped[str | None]
    logo_file_id: Mapped[uuid.UUID | None] = fk("files.id")
    address_line1: Mapped[str | None]
    address_line2: Mapped[str | None]
    city: Mapped[str | None]
    state: Mapped[str | None]
    state_code: Mapped[str | None] = mapped_column(CHAR(2))   # GST state code ('37' = Andhra Pradesh)
    pincode: Mapped[str | None]
    email: Mapped[str | None]
    secondary_email: Mapped[str | None]
    accounts_email: Mapped[str | None]
    phone: Mapped[str | None]
    website: Mapped[str | None]
    pan: Mapped[str | None]
    gstin: Mapped[str | None]
    llpin: Mapped[str | None]
    signatory_name: Mapped[str | None]
    signatory_designation: Mapped[str | None]
    signature_file_id: Mapped[uuid.UUID | None] = fk("files.id")
    fy_start_month: Mapped[int] = mapped_column(SmallInteger, server_default="4")
    invoice_terms: Mapped[str | None]
    invoice_footer: Mapped[str | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"), onupdate=text("now()"))
    updated_by: Mapped[uuid.UUID | None] = user_fk()

    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)


class NumberSeries(Base):
    """Document number formats, editable from Settings. See services/numbering.py."""
    __tablename__ = "number_series"

    code: Mapped[str] = mapped_column(primary_key=True)    # INV_PROJECT, INV_WORKSHOP, ..., EMPLOYEE
    prefix: Mapped[str]                                    # FYNPR251128 (251128 is a fixed code, not a date)
    period_format: Mapped[str] = mapped_column(server_default="")   # '' = running counter, never resets
    seq_width: Mapped[int] = mapped_column(SmallInteger, server_default="2")  # minimum digits
    description: Mapped[str | None]
    is_active: Mapped[bool] = mapped_column(server_default=true())


class DocumentSequence(Base):
    __tablename__ = "document_sequences"

    series_code: Mapped[str] = mapped_column(ForeignKey("number_series.code"), primary_key=True)
    period_key: Mapped[str] = mapped_column(primary_key=True)
    last_value: Mapped[int]


class MasterOption(UUIDPk, Base):
    """Simple lookups: designation, department, payment_method, engagement_category..."""
    __tablename__ = "master_options"

    list_code: Mapped[str]
    code: Mapped[str]
    label: Mapped[str]
    sort_order: Mapped[int] = mapped_column(server_default="0")
    is_active: Mapped[bool] = mapped_column(server_default=true())

    __table_args__ = (UniqueConstraint("list_code", "code", name="uq_master_options_list_code"),)


class FinanceCategory(UUIDPk, Base):
    __tablename__ = "finance_categories"

    direction: Mapped[str]
    code: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    parent_id: Mapped[uuid.UUID | None] = fk("finance_categories.id")
    is_operating: Mapped[bool] = mapped_column(server_default=true())
    is_active: Mapped[bool] = mapped_column(server_default=true())

    __table_args__ = (check_in("direction", "credit", "debit"),)


class TaxRate(UUIDPk, Base):
    __tablename__ = "tax_rates"

    name: Mapped[str]
    rate: Mapped[Decimal] = money(5, 2)
    is_exempt: Mapped[bool] = mapped_column(server_default=false())
    is_active: Mapped[bool] = mapped_column(server_default=true())

    __table_args__ = (CheckConstraint("rate >= 0", name="rate_non_negative"),)


class Skill(UUIDPk, Base):
    __tablename__ = "skills"

    name: Mapped[str] = mapped_column(unique=True)
    category: Mapped[str | None]
