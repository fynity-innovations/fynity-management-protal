"""Bank accounts, the ledger, client receipts, expenses and reimbursements.

Rules (enforced by constraints + triggers in app/models/sql/):
  * only services/ledger.py writes `transactions`; one row per source record
  * posted amounts never change — corrections are reversal rows
  * founder/employee-paid expenses never touch the ledger until reimbursed
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Computed, Index, Numeric, PrimaryKeyConstraint, text, true
from sqlalchemy.orm import relationship

from app.models.base import (Audited, Base, CreatedAt, CreatedBy, Mapped, UUIDPk, check_in, fk, mapped_column,
                             money, user_fk)


class BankAccount(Audited, Base):
    __tablename__ = "bank_accounts"

    name: Mapped[str]                                   # 'HDFC Current', 'Petty Cash'
    kind: Mapped[str] = mapped_column(server_default="bank")
    bank_name: Mapped[str | None]
    branch: Mapped[str | None]
    account_no_enc: Mapped[bytes | None]
    account_last4: Mapped[str | None]
    ifsc: Mapped[str | None]
    upi_id: Mapped[str | None]
    opening_balance: Mapped[Decimal] = mapped_column(server_default="0")
    opening_date: Mapped[date]
    show_on_invoice: Mapped[bool] = mapped_column(server_default=text("false"))
    is_active: Mapped[bool] = mapped_column(server_default=true())

    __table_args__ = (check_in("kind", "bank", "cash", "upi_wallet"),)


class BankReconciliation(UUIDPk, Base):
    __tablename__ = "bank_reconciliations"

    bank_account_id: Mapped[uuid.UUID] = fk("bank_accounts.id")
    statement_date: Mapped[date]
    statement_balance: Mapped[Decimal]
    ledger_balance: Mapped[Decimal]
    difference: Mapped[Decimal] = mapped_column(Numeric(14, 2), Computed("statement_balance - ledger_balance"))
    statement_file_id: Mapped[uuid.UUID | None] = fk("files.id")
    notes: Mapped[str | None]
    reconciled_by: Mapped[uuid.UUID] = user_fk()
    reconciled_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Transaction(Audited, Base):
    """Company ledger (bank/cash). Never deleted; amounts immutable (trigger)."""
    __tablename__ = "transactions"

    txn_no: Mapped[str] = mapped_column(unique=True)
    txn_date: Mapped[date]
    direction: Mapped[str]
    amount: Mapped[Decimal]
    bank_account_id: Mapped[uuid.UUID] = fk("bank_accounts.id")
    category_id: Mapped[uuid.UUID] = fk("finance_categories.id")
    description: Mapped[str]
    counterparty_name: Mapped[str | None]
    client_id: Mapped[uuid.UUID | None] = fk("clients.id")
    vendor_id: Mapped[uuid.UUID | None] = fk("vendors.id")
    user_id: Mapped[uuid.UUID | None] = user_fk()           # founder contribution / reimbursement payee
    employee_id: Mapped[uuid.UUID | None] = fk("employees.id")
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id", index=True)
    source_type: Mapped[str]
    source_id: Mapped[uuid.UUID | None]
    payment_method: Mapped[str | None]
    reference_no: Mapped[str | None]                        # UTR / cheque / UPI ref
    proof_file_id: Mapped[uuid.UUID | None] = fk("files.id")
    status: Mapped[str] = mapped_column(server_default="posted")
    reversal_of_id: Mapped[uuid.UUID | None] = fk("transactions.id", unique=True)
    reversal_reason: Mapped[str | None]
    reconciliation_id: Mapped[uuid.UUID | None] = fk("bank_reconciliations.id")
    idempotency_key: Mapped[str | None] = mapped_column(unique=True)

    __table_args__ = (
        check_in("direction", "credit", "debit"),
        check_in("source_type", "manual", "receipt", "bill_payment", "expense", "payslip", "reimbursement",
                 "reversal"),
        check_in("status", "posted", "reversed"),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("(source_type = 'manual') = (source_id IS NULL)", name="manual_has_no_source"),
        CheckConstraint("(source_type = 'reversal') = (reversal_of_id IS NOT NULL)", name="reversal_link"),
        Index("ux_txn_source", "source_type", "source_id", unique=True,
              postgresql_where=text("source_id IS NOT NULL AND source_type <> 'reversal'")),
        Index("ix_txn_bank_date", "bank_account_id", "txn_date"),
        Index("ix_txn_reference", "reference_no", postgresql_where=text("reference_no IS NOT NULL")),
    )


class Receipt(Audited, Base):
    """Money actually received from a client."""
    __tablename__ = "receipts"

    receipt_no: Mapped[str] = mapped_column(unique=True)
    client_id: Mapped[uuid.UUID | None] = fk("clients.id")
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id", index=True)
    received_date: Mapped[date]
    amount: Mapped[Decimal]
    tds_deducted: Mapped[Decimal] = mapped_column(server_default="0")
    bank_account_id: Mapped[uuid.UUID] = fk("bank_accounts.id")
    payment_method: Mapped[str]
    reference_no: Mapped[str | None]
    description: Mapped[str | None]
    proof_file_id: Mapped[uuid.UUID | None] = fk("files.id")
    status: Mapped[str] = mapped_column(server_default="active")
    reversed_at: Mapped[datetime | None]
    reversed_by: Mapped[uuid.UUID | None] = user_fk()
    reversal_reason: Mapped[str | None]
    idempotency_key: Mapped[str] = mapped_column(unique=True)

    allocations: Mapped[list["ReceiptAllocation"]] = relationship(back_populates="receipt")

    __table_args__ = (
        check_in("status", "active", "reversed"),
        CheckConstraint("amount > 0", name="amount_positive"),
    )


class ReceiptAllocation(UUIDPk, Base):
    """Split one receipt across payment phases and/or invoices."""
    __tablename__ = "receipt_allocations"

    receipt_id: Mapped[uuid.UUID] = fk("receipts.id")
    payment_phase_id: Mapped[uuid.UUID | None] = fk("payment_phases.id", index=True)
    invoice_id: Mapped[uuid.UUID | None] = fk("invoices.id", index=True)
    amount: Mapped[Decimal]

    receipt: Mapped[Receipt] = relationship(back_populates="allocations")

    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("payment_phase_id IS NOT NULL OR invoice_id IS NOT NULL", name="has_target"),
    )


class Expense(Audited, Base):
    """Every business cost. paid_source separates company-paid from personally-paid (claims)."""
    __tablename__ = "expenses"

    expense_no: Mapped[str] = mapped_column(unique=True)
    expense_date: Mapped[date]
    category_id: Mapped[uuid.UUID] = fk("finance_categories.id")
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id", index=True)
    section_id: Mapped[uuid.UUID | None] = fk("workshop_sections.id", index=True)   # program centre / section
    bill_id: Mapped[uuid.UUID | None] = fk("bills.id")
    vendor_id: Mapped[uuid.UUID | None] = fk("vendors.id")
    payee_employee_id: Mapped[uuid.UUID | None] = fk("employees.id")   # trainer / consultant being paid
    description: Mapped[str]
    amount: Mapped[Decimal]
    paid_source: Mapped[str]
    paid_by_user_id: Mapped[uuid.UUID | None] = user_fk()             # who paid personally
    bank_account_id: Mapped[uuid.UUID | None] = fk("bank_accounts.id")
    payment_method: Mapped[str | None]
    reference_no: Mapped[str | None]
    receipt_file_id: Mapped[uuid.UUID | None] = fk("files.id")
    notes: Mapped[str | None]
    claim_status: Mapped[str] = mapped_column(server_default="not_applicable")
    submitted_at: Mapped[datetime | None]
    reviewed_by: Mapped[uuid.UUID | None] = user_fk()
    reviewed_at: Mapped[datetime | None]
    review_note: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="active")
    cancel_reason: Mapped[str | None]
    idempotency_key: Mapped[str | None] = mapped_column(unique=True)

    __table_args__ = (
        check_in("paid_source", "company_account", "founder_personal", "employee_personal"),
        check_in("claim_status", "not_applicable", "unclaimed", "submitted", "under_review", "approved",
                 "rejected", "reimbursement_pending", "reimbursed"),
        check_in("status", "active", "cancelled"),
        CheckConstraint("amount > 0", name="amount_positive"),
        # company-paid → no claim possible; personally paid → must name the payer
        CheckConstraint(
            "(paid_source = 'company_account' AND claim_status = 'not_applicable' AND bank_account_id IS NOT NULL)"
            " OR (paid_source <> 'company_account' AND claim_status <> 'not_applicable'"
            " AND paid_by_user_id IS NOT NULL)",
            name="paid_source_rules"),
        Index("ix_expenses_claim", "paid_by_user_id", "claim_status"),
    )


class Reimbursement(UUIDPk, CreatedAt, CreatedBy, Base):
    """One bank payout settling one or more approved claims."""
    __tablename__ = "reimbursements"

    payee_user_id: Mapped[uuid.UUID] = user_fk()
    paid_date: Mapped[date]
    amount: Mapped[Decimal]
    bank_account_id: Mapped[uuid.UUID] = fk("bank_accounts.id")
    payment_method: Mapped[str]
    reference_no: Mapped[str | None]
    proof_file_id: Mapped[uuid.UUID | None] = fk("files.id")
    idempotency_key: Mapped[str] = mapped_column(unique=True)

    __table_args__ = (CheckConstraint("amount > 0", name="amount_positive"),)


class ReimbursementItem(Base):
    __tablename__ = "reimbursement_items"

    reimbursement_id: Mapped[uuid.UUID] = fk("reimbursements.id")
    expense_id: Mapped[uuid.UUID] = fk("expenses.id", unique=True)    # an expense is reimbursed once
    amount: Mapped[Decimal]

    __table_args__ = (
        PrimaryKeyConstraint("reimbursement_id", "expense_id"),
        CheckConstraint("amount > 0", name="amount_positive"),
    )
