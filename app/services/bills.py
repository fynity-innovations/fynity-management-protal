"""Vendor bills (PRD §8.3). Paying a bill records an expense (company account → ledger, or founder → claim)."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select

from app.extensions import db
from app.models import Bill, Expense, Vendor
from app.services import audit
from app.services.expenses import ExpenseError, record_expense
from app.services.numbering import next_number

BILL_FIELDS = ["vendor_bill_no", "vendor_id", "bill_date", "due_date", "description", "category_id", "engagement_id",
               "amount_before_tax", "tax_amount", "tds_amount", "total_amount", "notes"]


class BillError(ValueError):
    pass


def _d(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.01"))


def paid_amount(bill_id) -> Decimal:
    return db.session.scalar(select(func.coalesce(func.sum(Expense.amount), 0)).where(
        Expense.bill_id == bill_id, Expense.status == "active")) or Decimal("0")


def payable(bill: Bill) -> Decimal:
    return bill.total_amount - (bill.tds_amount or 0)


def refresh_status(bill: Bill) -> None:
    if bill.status in ("draft", "cancelled"):
        return
    paid = paid_amount(bill.id)
    bill.status = "paid" if paid >= payable(bill) else ("partially_paid" if paid > 0 else "unpaid")


def save_bill(bill: Bill | None, data: dict, actor) -> Bill:
    vendor = db.session.get(Vendor, data.get("vendor_id"))
    if vendor is None:
        raise BillError("Choose the vendor.")
    before_tax, tax, tds = _d(data.get("amount_before_tax")), _d(data.get("tax_amount")), _d(data.get("tds_amount"))
    if before_tax <= 0:
        raise BillError("Enter the bill amount.")
    if tds > before_tax + tax:
        raise BillError("TDS can't be more than the bill total.")
    creating = bill is None
    if not creating and paid_amount(bill.id) > before_tax + tax - tds:
        raise BillError("Payments already exceed the new amount.")
    vbn = (data.get("vendor_bill_no") or "").strip() or None
    if vbn:
        clash = db.session.scalar(select(Bill.id).where(Bill.vendor_id == vendor.id, Bill.vendor_bill_no == vbn,
                                                        *( [Bill.id != bill.id] if bill else [])))
        if clash:
            raise BillError("This vendor bill number is already recorded.")
    if creating:
        bill = Bill(bill_ref=next_number("BILL"), created_by=actor.id, status="unpaid")
        db.session.add(bill)
        before = {}
    else:
        before = audit.snapshot(bill, BILL_FIELDS)
    bill.vendor_bill_no, bill.vendor_id = vbn, vendor.id
    bill.bill_date, bill.due_date = data["bill_date"], data.get("due_date")
    bill.description = (data.get("description") or "").strip() or None
    bill.category_id, bill.engagement_id = data["category_id"], data.get("engagement_id")
    bill.amount_before_tax, bill.tax_amount, bill.tds_amount = before_tax, tax, tds
    bill.total_amount = before_tax + tax
    bill.notes = (data.get("notes") or "").strip() or None
    if data.get("bill_file_id"):
        bill.bill_file_id = data["bill_file_id"]
    bill.updated_by = actor.id
    db.session.flush()
    refresh_status(bill)
    after = audit.snapshot(bill, BILL_FIELDS)
    old, new = ({}, after) if creating else audit.changes(before, after)
    if new:
        audit.record("create" if creating else "update", "bill", bill.id, module="bills", old=old or None, new=new,
                     actor=actor, refs={"bill_ref": bill.bill_ref})
    return bill


def pay(bill: Bill, *, amount, paid_date, paid_source: str, actor, bank_account_id=None, paid_by_user_id=None,
        payment_method=None, reference_no=None, receipt_file_id=None, idempotency_key=None) -> Expense:
    if bill.status in ("cancelled", "paid", "draft"):
        raise BillError("This bill isn't open for payment.")
    due = payable(bill) - paid_amount(bill.id)
    amount = _d(amount)
    if amount > due:
        raise BillError(f"₹{amount:,.2f} is more than the ₹{due:,.2f} still payable.")
    vendor = db.session.get(Vendor, bill.vendor_id)
    try:
        e = record_expense(expense_date=paid_date, category_id=bill.category_id,
                           description=f"{vendor.name} — bill {bill.vendor_bill_no or bill.bill_ref}", amount=amount,
                           paid_source=paid_source, paid_by_user_id=paid_by_user_id, bank_account_id=bank_account_id,
                           engagement_id=bill.engagement_id, vendor_id=vendor.id, bill_id=bill.id,
                           payment_method=payment_method, reference_no=reference_no, receipt_file_id=receipt_file_id,
                           actor=actor, submit_claim=True, idempotency_key=idempotency_key)
    except ExpenseError as exc:
        raise BillError(str(exc)) from exc
    refresh_status(bill)
    audit.record("pay", "bill", bill.id, module="bills", actor=actor, new={"amount": amount, "status": bill.status},
                 refs={"expense_no": e.expense_no})
    return e


def cancel(bill: Bill, reason: str, actor) -> None:
    if not reason.strip():
        raise BillError("A reason is required.")
    if paid_amount(bill.id) > 0:
        raise BillError("Payments are recorded on this bill. Cancel those expenses first.")
    bill.status, bill.cancel_reason = "cancelled", reason.strip()
    audit.record("cancel", "bill", bill.id, module="bills", actor=actor, reason=reason.strip())


def render_pdf(bill: Bill) -> bytes:
    from flask import render_template
    from weasyprint import HTML

    from app.models import FinanceCategory, Engagement, User
    from app.services.invoice_pdf import company_context
    vendor = db.session.get(Vendor, bill.vendor_id)
    payments = db.session.scalars(select(Expense).where(Expense.bill_id == bill.id, Expense.status == "active")
                                  .order_by(Expense.expense_date)).all()
    eng = db.session.get(Engagement, bill.engagement_id) if bill.engagement_id else None
    from app.models import BankAccount
    ctx_bill = {
        "bill_ref": bill.bill_ref, "vendor_bill_no": bill.vendor_bill_no, "status": bill.status,
        "bill_date": bill.bill_date, "due_date": bill.due_date, "vendor": vendor,
        "category_name": db.session.get(FinanceCategory, bill.category_id).name,
        "engagement": eng, "description": bill.description or "", "amount_before_tax": bill.amount_before_tax,
        "tax_amount": bill.tax_amount, "tds_amount": bill.tds_amount, "total_amount": bill.total_amount,
        "paid_amount": paid_amount(bill.id), "balance": payable(bill) - paid_amount(bill.id),
        "payments": [{"date": p.expense_date,
                      "paid_from": (db.session.get(BankAccount, p.bank_account_id).name if p.bank_account_id
                                    else f"Paid personally by {db.session.get(User, p.paid_by_user_id).full_name}"),
                      "method": p.payment_method or "—", "reference_no": p.reference_no, "amount": p.amount}
                     for p in payments],
        "notes": bill.notes, "created_by_name": (db.session.get(User, bill.created_by).full_name if bill.created_by else ""),
        "approved_by_name": "",
    }
    html = render_template("pdf/bill.html", company=company_context(), bill=ctx_bill)
    return HTML(string=html).write_pdf()
