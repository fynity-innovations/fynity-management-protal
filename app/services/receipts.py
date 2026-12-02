"""Client money received against payment phases (PRD §5.4, §7.3).

Guarantees:
  * partial payments: a phase can receive many receipts; it is "received" only when fully covered
  * no overpayment of a phase
  * no double posting: the form carries an idempotency key; a repeat submit returns the first receipt
  * duplicate payment references (UTR/cheque) are flagged and need explicit confirmation
  * receipt + allocation + ledger credit + audit happen in ONE database transaction
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select

from app.extensions import db
from app.models import Engagement, PaymentPhase, Receipt, ReceiptAllocation, Transaction
from app.services import audit, ledger
from app.services.numbering import next_number
from app.utils.dates import today_ist


class ReceiptError(ValueError):
    pass


class DuplicateReference(ReceiptError):
    def __init__(self, existing: str):
        super().__init__(f"Payment reference already recorded on {existing}.")
        self.existing = existing


def phase_received(phase_id: uuid.UUID) -> Decimal:
    return db.session.scalar(
        select(func.coalesce(func.sum(ReceiptAllocation.amount), 0))
        .join(Receipt, Receipt.id == ReceiptAllocation.receipt_id)
        .where(ReceiptAllocation.payment_phase_id == phase_id, Receipt.status == "active")) or Decimal("0")


def engagement_received(engagement_id: uuid.UUID) -> Decimal:
    return db.session.scalar(select(func.coalesce(func.sum(Receipt.amount), 0))
                             .where(Receipt.engagement_id == engagement_id, Receipt.status == "active")) or Decimal("0")


def _duplicate_reference(reference_no: str | None) -> str | None:
    ref = (reference_no or "").strip()
    if len(ref) < 4:
        return None
    hit = db.session.scalar(select(Receipt.receipt_no).where(func.upper(Receipt.reference_no) == ref.upper(),
                                                             Receipt.status == "active").limit(1))
    if hit:
        return f"receipt {hit}"
    txn = ledger.find_reference(ref)
    return f"transaction {txn.txn_no}" if txn else None


def record_phase_receipt(phase_id: uuid.UUID, *, amount: Decimal, received_date: date, bank_account_id: uuid.UUID,
                         payment_method: str, reference_no: str | None, description: str | None,
                         idempotency_key: str, actor, proof_file_id=None,
                         confirm_duplicate_reference: bool = False) -> tuple[Receipt, bool]:
    """Returns (receipt, created). created=False means this exact submission was already recorded."""
    if not idempotency_key:
        raise ReceiptError("The form expired. Reload the page and try again.")
    existing = db.session.scalar(select(Receipt).where(Receipt.idempotency_key == idempotency_key))
    if existing is not None:
        return existing, False

    phase = db.session.scalar(select(PaymentPhase).where(PaymentPhase.id == phase_id).with_for_update())
    if phase is None:
        raise ReceiptError("Payment phase not found.")
    eng = db.session.get(Engagement, phase.engagement_id)
    amount = Decimal(str(amount)).quantize(Decimal("0.01"))
    balance = phase.expected_amount - phase_received(phase.id)
    if amount <= 0:
        raise ReceiptError("Amount received must be greater than zero.")
    if balance <= 0:
        raise ReceiptError(f"{phase.name} is already fully received.")
    if amount > balance:
        raise ReceiptError(f"₹{amount:,.2f} is more than the ₹{balance:,.2f} still due on {phase.name}. "
                           "Increase the phase amount first if the client paid more.")
    if received_date > today_ist():
        raise ReceiptError("The received date can't be in the future.")
    dup = _duplicate_reference(reference_no)
    if dup and not confirm_duplicate_reference:
        raise DuplicateReference(dup)

    receipt = Receipt(receipt_no=next_number("RECEIPT"), client_id=eng.client_id, engagement_id=eng.id,
                      received_date=received_date, amount=amount, bank_account_id=bank_account_id,
                      payment_method=payment_method, reference_no=(reference_no or "").strip() or None,
                      description=(description or "").strip() or None, proof_file_id=proof_file_id,
                      idempotency_key=idempotency_key, created_by=actor.id, updated_by=actor.id)
    db.session.add(receipt)
    db.session.flush()
    from app.services.invoices import open_invoice_for_phase, refresh_status
    invoice = open_invoice_for_phase(phase.id)
    db.session.add(ReceiptAllocation(receipt_id=receipt.id, payment_phase_id=phase.id,
                                     invoice_id=invoice.id if invoice else None, amount=amount))
    db.session.flush()
    if invoice is not None:
        refresh_status(invoice)

    txn = ledger.post(direction="credit", amount=amount, txn_date=received_date, bank_account_id=bank_account_id,
                      category_id=ledger.category(ledger.CATEGORY_FOR_TYPE[eng.type]).id,
                      description=f"{phase.name} — {eng.title}", source_type="receipt", source_id=receipt.id,
                      client_id=eng.client_id, engagement_id=eng.id, payment_method=payment_method,
                      reference_no=reference_no, proof_file_id=proof_file_id, actor=actor)
    audit.record("receive_payment", eng.type, eng.id, module=f"{eng.type}s", actor=actor,
                 new={"phase": phase.name, "amount": amount, "balance_after": balance - amount},
                 reason="Confirmed despite duplicate reference" if dup else None,
                 refs={"receipt_no": receipt.receipt_no, "txn_no": txn.txn_no, "phase_id": phase.id,
                       "invoice_no": invoice.invoice_no if invoice else None})
    return receipt, True


def record_invoice_receipt(invoice_id: uuid.UUID, *, amount: Decimal, received_date: date, bank_account_id: uuid.UUID,
                           payment_method: str, reference_no: str | None, description: str | None,
                           idempotency_key: str, actor, proof_file_id=None,
                           confirm_duplicate_reference: bool = False) -> tuple[Receipt, bool]:
    """Payment against an invoice that has no payment phase (e.g. standalone FYNOT… invoices)."""
    from app.models import Invoice
    from app.services.invoices import received_on, refresh_status
    if not idempotency_key:
        raise ReceiptError("The form expired. Reload the page and try again.")
    existing = db.session.scalar(select(Receipt).where(Receipt.idempotency_key == idempotency_key))
    if existing is not None:
        return existing, False
    inv = db.session.scalar(select(Invoice).where(Invoice.id == invoice_id).with_for_update())
    if inv is None or inv.status not in ("issued", "partially_paid"):
        raise ReceiptError("Payments can only be recorded on issued, unpaid invoices.")
    if inv.payment_phase_id:
        raise ReceiptError("This invoice belongs to a payment phase — record the payment on the phase.")
    amount = Decimal(str(amount)).quantize(Decimal("0.01"))
    balance = inv.total_amount - received_on(inv.id)
    if amount <= 0:
        raise ReceiptError("Amount received must be greater than zero.")
    if amount > balance:
        raise ReceiptError(f"₹{amount:,.2f} is more than the ₹{balance:,.2f} due on {inv.invoice_no}.")
    if received_date > today_ist():
        raise ReceiptError("The received date can't be in the future.")
    dup = _duplicate_reference(reference_no)
    if dup and not confirm_duplicate_reference:
        raise DuplicateReference(dup)
    eng = db.session.get(Engagement, inv.engagement_id) if inv.engagement_id else None
    receipt = Receipt(receipt_no=next_number("RECEIPT"), client_id=inv.client_id, engagement_id=inv.engagement_id,
                      received_date=received_date, amount=amount, bank_account_id=bank_account_id,
                      payment_method=payment_method, reference_no=(reference_no or "").strip() or None,
                      description=(description or "").strip() or None, proof_file_id=proof_file_id,
                      idempotency_key=idempotency_key, created_by=actor.id, updated_by=actor.id)
    db.session.add(receipt)
    db.session.flush()
    db.session.add(ReceiptAllocation(receipt_id=receipt.id, invoice_id=inv.id, amount=amount))
    db.session.flush()
    code = ledger.CATEGORY_FOR_TYPE[eng.type] if eng else "other_income"
    txn = ledger.post(direction="credit", amount=amount, txn_date=received_date, bank_account_id=bank_account_id,
                      category_id=ledger.category(code).id, description=f"Payment for invoice {inv.invoice_no}",
                      source_type="receipt", source_id=receipt.id, client_id=inv.client_id,
                      engagement_id=inv.engagement_id, payment_method=payment_method, reference_no=reference_no,
                      proof_file_id=proof_file_id, actor=actor)
    refresh_status(inv)
    audit.record("receive_payment", "invoice", inv.id, module="invoices", actor=actor,
                 new={"amount": amount, "balance_after": balance - amount, "status": inv.status},
                 reason="Confirmed despite duplicate reference" if dup else None,
                 refs={"receipt_no": receipt.receipt_no, "txn_no": txn.txn_no, "invoice_no": inv.invoice_no})
    return receipt, True


def reverse_receipt(receipt: Receipt, reason: str, actor) -> None:
    if receipt.status != "active":
        raise ReceiptError(f"{receipt.receipt_no} is already reversed.")
    if not reason or not reason.strip():
        raise ReceiptError("A reason is required.")
    txn = db.session.scalar(select(Transaction).where(Transaction.source_type == "receipt",
                                                      Transaction.source_id == receipt.id))
    if txn is not None and txn.status == "posted":
        ledger.reverse(txn, f"Receipt {receipt.receipt_no} reversed — {reason.strip()}", actor)
    receipt.status = "reversed"
    receipt.reversed_at = datetime.now(timezone.utc)
    receipt.reversed_by = actor.id
    receipt.reversal_reason = reason.strip()
    db.session.flush()
    from app.models import Invoice
    from app.services.invoices import refresh_status
    for inv_id in db.session.scalars(select(ReceiptAllocation.invoice_id).where(
            ReceiptAllocation.receipt_id == receipt.id, ReceiptAllocation.invoice_id.is_not(None))):
        refresh_status(db.session.get(Invoice, inv_id))
    eng = db.session.get(Engagement, receipt.engagement_id) if receipt.engagement_id else None
    audit.record("reverse_payment", eng.type if eng else "receipt", eng.id if eng else receipt.id,
                 module=f"{eng.type}s" if eng else "finance", actor=actor, reason=reason.strip(),
                 old={"amount": receipt.amount, "status": "active"}, new={"status": "reversed"},
                 refs={"receipt_no": receipt.receipt_no})
