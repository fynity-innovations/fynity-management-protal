"""The company ledger. This module is the ONLY writer of `transactions`.

  * post()    — new credit/debit; auto-posted rows carry (source_type, source_id), unique in the DB
  * reverse() — corrections never edit amounts: an opposite row cancels the original (PRD §10.4, §24.3)
  * edit_details() — non-money fields only, reason required, old/new values audited
"""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select

from app.extensions import db
from app.models import BankAccount, FinanceCategory, Transaction
from app.services import audit
from app.services.numbering import next_number
from app.utils.dates import today_ist

CATEGORY_FOR_TYPE = {"project": "project_payment", "workshop": "workshop_payment",
                     "program": "program_payment", "event": "event_payment"}
TXN_FIELDS = ["txn_no", "txn_date", "direction", "amount", "bank_account_id", "category_id", "description",
              "counterparty_name", "engagement_id", "source_type", "payment_method", "reference_no", "status"]
EDITABLE = ["description", "category_id", "counterparty_name", "payment_method", "reference_no"]


class LedgerError(ValueError):
    pass


def category(code: str) -> FinanceCategory:
    cat = db.session.scalar(select(FinanceCategory).where(FinanceCategory.code == code))
    if cat is None:
        raise LedgerError(f"Finance category {code!r} is missing — run `flask seed`.")
    return cat


def find_reference(reference_no: str | None, exclude_id: uuid.UUID | None = None) -> Transaction | None:
    """A posted, non-reversed transaction that already carries this payment reference (UTR/cheque/UPI)."""
    ref = (reference_no or "").strip()
    if len(ref) < 4:
        return None
    stmt = select(Transaction).where(func.upper(Transaction.reference_no) == ref.upper(),
                                     Transaction.status == "posted", Transaction.source_type != "reversal")
    if exclude_id:
        stmt = stmt.where(Transaction.id != exclude_id)
    return db.session.scalars(stmt.limit(1)).first()


def post(*, direction: str, amount: Decimal, txn_date: date, bank_account_id: uuid.UUID, category_id: uuid.UUID,
         description: str, actor, source_type: str = "manual", source_id: uuid.UUID | None = None,
         client_id=None, vendor_id=None, user_id=None, employee_id=None, engagement_id=None,
         payment_method: str | None = None, reference_no: str | None = None, counterparty_name: str | None = None,
         proof_file_id=None, idempotency_key: str | None = None) -> Transaction:
    amount = Decimal(str(amount)).quantize(Decimal("0.01"))
    if amount <= 0:
        raise LedgerError("Amount must be greater than zero.")
    if direction not in ("credit", "debit"):
        raise LedgerError("Direction must be credit or debit.")
    bank = db.session.get(BankAccount, bank_account_id)
    if bank is None or not bank.is_active:
        raise LedgerError("Choose an active bank or cash account.")
    cat = db.session.get(FinanceCategory, category_id)
    if cat is None or not cat.is_active:
        raise LedgerError("Choose an active category.")
    if cat.direction != direction:
        raise LedgerError(f"“{cat.name}” is a {'income' if cat.direction == 'credit' else 'expense'} category.")
    if txn_date > today_ist():
        raise LedgerError("A transaction date can't be in the future.")

    t = Transaction(txn_no=next_number("TXN"), txn_date=txn_date, direction=direction, amount=amount,
                    bank_account_id=bank.id, category_id=cat.id, description=description.strip(),
                    source_type=source_type, source_id=source_id, client_id=client_id, vendor_id=vendor_id,
                    user_id=user_id, employee_id=employee_id, engagement_id=engagement_id,
                    payment_method=payment_method or None, reference_no=(reference_no or "").strip() or None,
                    counterparty_name=(counterparty_name or "").strip() or None, proof_file_id=proof_file_id,
                    idempotency_key=idempotency_key, created_by=actor.id, updated_by=actor.id)
    db.session.add(t)
    db.session.flush()
    audit.record("post", "transaction", t.id, module="finance", new=audit.snapshot(t, TXN_FIELDS), actor=actor)
    return t


def reverse(txn: Transaction, reason: str, actor, on_date: date | None = None) -> Transaction:
    if not reason or not reason.strip():
        raise LedgerError("A reason is required to reverse a transaction.")
    if txn.status == "reversed":
        raise LedgerError(f"{txn.txn_no} is already reversed.")
    if txn.source_type == "reversal":
        raise LedgerError("A reversal entry can't itself be reversed. Post a new transaction instead.")
    r = Transaction(txn_no=next_number("TXN"), txn_date=on_date or today_ist(),
                    direction="debit" if txn.direction == "credit" else "credit", amount=txn.amount,
                    bank_account_id=txn.bank_account_id, category_id=txn.category_id,
                    description=f"Reversal of {txn.txn_no}: {reason.strip()}", source_type="reversal",
                    source_id=txn.id, reversal_of_id=txn.id, reversal_reason=reason.strip(),
                    client_id=txn.client_id, vendor_id=txn.vendor_id, user_id=txn.user_id,
                    employee_id=txn.employee_id, engagement_id=txn.engagement_id,
                    created_by=actor.id, updated_by=actor.id)
    txn.status = "reversed"
    txn.updated_by = actor.id
    db.session.add(r)
    db.session.flush()
    audit.record("reverse", "transaction", txn.id, module="finance", reason=reason.strip(), actor=actor,
                 old={"status": "posted"}, new={"status": "reversed"}, refs={"reversal_txn": r.txn_no})
    return r


def edit_details(txn: Transaction, data: dict, reason: str, actor) -> None:
    if not reason or not reason.strip():
        raise LedgerError("Give a reason for the change.")
    if txn.source_type == "reversal":
        raise LedgerError("Reversal entries can't be edited.")
    before = audit.snapshot(txn, EDITABLE)
    if "category_id" in data and data["category_id"]:
        cat = db.session.get(FinanceCategory, data["category_id"])
        if cat is None or cat.direction != txn.direction:
            raise LedgerError("The category must match the transaction direction.")
    for k in EDITABLE:
        if k in data:
            v = data[k]
            setattr(txn, k, (v.strip() or None) if isinstance(v, str) else v)
    if not txn.description:
        raise LedgerError("A description is required.")
    txn.updated_by = actor.id
    old, new = audit.changes(before, audit.snapshot(txn, EDITABLE))
    if new:
        audit.record("update", "transaction", txn.id, module="finance", old=old, new=new, reason=reason.strip(),
                     actor=actor)
