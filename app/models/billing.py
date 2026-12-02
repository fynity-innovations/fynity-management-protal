"""Invoices (receivables) and vendor bills (payables)."""
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CHAR, CheckConstraint, ForeignKey, SmallInteger, UniqueConstraint, text
from sqlalchemy.orm import relationship

from app.models.base import Audited, Base, Mapped, UUIDPk, check_in, fk, mapped_column, money, user_fk

INVOICE_LAYOUTS = ("workshop", "instalment", "itemized")   # → app/templates/pdf/invoice.html


class Invoice(Audited, Base):
    __tablename__ = "invoices"

    invoice_no: Mapped[str | None] = mapped_column(unique=True)   # NULL while draft; assigned on issue
    series_code: Mapped[str] = fk("number_series.code")
    source: Mapped[str] = mapped_column(server_default="portal")  # 'imported' = pre-portal invoice
    layout: Mapped[str] = mapped_column(server_default="itemized")
    details: Mapped[dict] = mapped_column(server_default=text("'{}'::jsonb"))   # layout snapshot for the PDF
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id", index=True)
    payment_phase_id: Mapped[uuid.UUID | None] = fk("payment_phases.id")       # instalment invoices
    section_id: Mapped[uuid.UUID | None] = fk("workshop_sections.id", index=True)   # section-wise workshop invoice
    client_id: Mapped[uuid.UUID] = fk("clients.id", index=True)
    invoice_date: Mapped[date]
    due_date: Mapped[date | None]
    status: Mapped[str] = mapped_column(server_default="draft")   # 'overdue' is derived, not stored

    # bill-to snapshot, frozen at issue
    bill_to_attention: Mapped[str | None]                         # 'Accounts Department'
    bill_to_name: Mapped[str]
    bill_to_contact: Mapped[str | None]
    bill_to_address: Mapped[str | None]
    bill_to_gstin: Mapped[str | None]
    bill_to_state_code: Mapped[str | None] = mapped_column(CHAR(2))
    bill_to_email: Mapped[str | None]
    bill_to_phone: Mapped[str | None]
    place_of_supply: Mapped[str | None] = mapped_column(CHAR(2))
    reference_no: Mapped[str | None]                              # PO / work order no.

    # totals — computed by services/invoices.py from line items
    subtotal: Mapped[Decimal] = mapped_column(server_default="0")
    discount_amount: Mapped[Decimal] = mapped_column(server_default="0")
    taxable_amount: Mapped[Decimal] = mapped_column(server_default="0")
    cgst_amount: Mapped[Decimal] = mapped_column(server_default="0")
    sgst_amount: Mapped[Decimal] = mapped_column(server_default="0")
    igst_amount: Mapped[Decimal] = mapped_column(server_default="0")
    round_off: Mapped[Decimal] = money(6, 2, server_default="0")
    total_amount: Mapped[Decimal] = mapped_column(server_default="0")
    amount_in_words: Mapped[str | None]

    bank_account_id: Mapped[uuid.UUID | None] = fk("bank_accounts.id")   # printed payment details
    notes: Mapped[str | None]
    terms: Mapped[str | None]
    pdf_file_id: Mapped[uuid.UUID | None] = fk("files.id")
    issued_at: Mapped[datetime | None]
    issued_by: Mapped[uuid.UUID | None] = user_fk()
    cancelled_at: Mapped[datetime | None]
    cancelled_by: Mapped[uuid.UUID | None] = user_fk()
    cancel_reason: Mapped[str | None]

    line_items: Mapped[list["InvoiceItem"]] = relationship(back_populates="invoice", order_by="InvoiceItem.seq",
                                                           cascade="all, delete-orphan")

    __table_args__ = (
        check_in("source", "portal", "imported"),
        check_in("layout", *INVOICE_LAYOUTS),
        check_in("status", "draft", "issued", "partially_paid", "paid", "cancelled"),
        CheckConstraint("status = 'draft' OR invoice_no IS NOT NULL", name="issued_has_number"),
        CheckConstraint("status <> 'cancelled' OR cancel_reason IS NOT NULL", name="cancel_needs_reason"),
        CheckConstraint("total_amount = taxable_amount + cgst_amount + sgst_amount + igst_amount + round_off",
                        name="total_matches"),
    )


class InvoiceItem(UUIDPk, Base):
    __tablename__ = "invoice_items"

    invoice_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(SmallInteger)
    description: Mapped[str]
    hsn_sac: Mapped[str | None]
    quantity: Mapped[Decimal] = money(12, 3, server_default="1")
    unit: Mapped[str | None]
    rate: Mapped[Decimal]
    discount: Mapped[Decimal] = mapped_column(server_default="0")
    taxable_amount: Mapped[Decimal]
    tax_rate: Mapped[Decimal] = money(5, 2, server_default="0")
    tax_amount: Mapped[Decimal] = mapped_column(server_default="0")
    line_total: Mapped[Decimal]

    invoice: Mapped[Invoice] = relationship(back_populates="line_items")

    __table_args__ = (
        UniqueConstraint("invoice_id", "seq", name="uq_invoice_items_invoice_seq"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("rate >= 0", name="rate_non_negative"),
    )


class Bill(Audited, Base):
    """Vendor bill. Payments against it are rows in `expenses` with bill_id set."""
    __tablename__ = "bills"

    bill_ref: Mapped[str] = mapped_column(unique=True)            # FYNBL251128001 (internal)
    vendor_bill_no: Mapped[str | None]                            # number printed on the vendor's bill
    vendor_id: Mapped[uuid.UUID] = fk("vendors.id")
    bill_date: Mapped[date]
    due_date: Mapped[date | None]
    description: Mapped[str | None]
    category_id: Mapped[uuid.UUID] = fk("finance_categories.id")
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id")
    amount_before_tax: Mapped[Decimal]
    tax_amount: Mapped[Decimal] = mapped_column(server_default="0")
    tds_amount: Mapped[Decimal] = mapped_column(server_default="0")
    total_amount: Mapped[Decimal]
    status: Mapped[str] = mapped_column(server_default="unpaid")
    bill_file_id: Mapped[uuid.UUID | None] = fk("files.id")      # vendor's original
    pdf_file_id: Mapped[uuid.UUID | None] = fk("files.id")       # our generated voucher
    notes: Mapped[str | None]
    cancel_reason: Mapped[str | None]

    __table_args__ = (
        check_in("status", "draft", "unpaid", "partially_paid", "paid", "cancelled"),
        CheckConstraint("amount_before_tax >= 0", name="amount_non_negative"),
        CheckConstraint("total_amount = amount_before_tax + tax_amount", name="total_matches"),
        UniqueConstraint("vendor_id", "vendor_bill_no", name="uq_bills_vendor_bill_no"),
    )
