"""Expenses, expense claims and reimbursements (PRD §9.3, §12).

  company_account   → money left a company account: ledger debit immediately, never reimbursable
  founder_personal  → a founder paid: unclaimed → submitted → approved → reimbursed (ledger debit only at payout)
  employee_personal → an employee's claim: submitted → approved / rejected → reimbursed
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select

from app.extensions import db
from app.models import (BankAccount, Employee, Expense, FinanceCategory, Reimbursement, ReimbursementItem,
                        Transaction, User)
from app.services import audit, ledger
from app.services.numbering import next_number
from app.utils.dates import today_ist

CLAIM_LABELS = {"not_applicable": "Company paid", "unclaimed": "Not claimed yet", "submitted": "Submitted",
                "under_review": "Under review", "approved": "Approved · awaiting payment",
                "reimbursement_pending": "Approved · awaiting payment", "rejected": "Rejected",
                "reimbursed": "Reimbursed"}
EXP_FIELDS = ["expense_date", "category_id", "engagement_id", "section_id", "description", "amount", "paid_source",
              "paid_by_user_id", "bank_account_id", "payment_method", "reference_no", "claim_status", "status"]


class ExpenseError(ValueError):
    pass


# "Project-related expenses" sub-categories must point at an engagement of the matching type.
CATEGORY_ENGAGEMENT_TYPE = {"project_expense": "project", "workshop_expense": "workshop",
                            "program_expense": "program", "event_expense": "event"}


def check_project_link(cat: FinanceCategory, engagement_id) -> None:
    want = CATEGORY_ENGAGEMENT_TYPE.get(cat.code)
    if not want:
        return
    from app.models import Engagement
    eng = db.session.get(Engagement, engagement_id) if engagement_id else None
    if eng is None:
        raise ExpenseError(f"“{cat.name}” is a project-related expense — choose which {want} it was for.")
    if eng.type != want:
        right = {v: k for k, v in CATEGORY_ENGAGEMENT_TYPE.items()}[eng.type]
        name = db.session.scalar(select(FinanceCategory.name).where(FinanceCategory.code == right))
        raise ExpenseError(f"{eng.code} is a {eng.type}, so use the “{name}” category.")


def _d(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.01"))


def record_expense(*, expense_date: date, category_id, description: str, amount, paid_source: str, actor,
                   paid_by_user_id=None, bank_account_id=None, engagement_id=None, vendor_id=None, bill_id=None,
                   payee_employee_id=None, payment_method=None, reference_no=None, receipt_file_id=None,
                   notes=None, submit_claim: bool = True, idempotency_key: str | None = None,
                   section_id=None) -> Expense:
    if idempotency_key:
        existing = db.session.scalar(select(Expense).where(Expense.idempotency_key == idempotency_key))
        if existing:
            return existing
    amount = _d(amount)
    if amount <= 0:
        raise ExpenseError("Amount must be greater than zero.")
    if expense_date > today_ist():
        raise ExpenseError("The expense date can't be in the future.")
    cat = db.session.get(FinanceCategory, category_id)
    if cat is None or cat.direction != "debit" or not cat.is_active or cat.code in ("exp_project", "exp_business"):
        raise ExpenseError("Choose an expense category.")
    check_project_link(cat, engagement_id)
    if section_id:
        from app.models import WorkshopSection
        sec = db.session.get(WorkshopSection, section_id)
        if sec is None or sec.deleted_at is not None or sec.engagement_id != engagement_id:
            raise ExpenseError("That centre / section doesn't belong to the chosen program or workshop.")
    if paid_source == "company_account":
        if not bank_account_id:
            raise ExpenseError("Choose the company account the money was paid from.")
        claim, paid_by = "not_applicable", None
    elif paid_source in ("founder_personal", "employee_personal"):
        if not paid_by_user_id:
            raise ExpenseError("Choose who paid from their own pocket.")
        claim, paid_by, bank_account_id = ("submitted" if submit_claim else "unclaimed"), paid_by_user_id, None
    else:
        raise ExpenseError("Choose who paid.")
    e = Expense(expense_no=next_number("EXPENSE"), expense_date=expense_date, category_id=cat.id,
                engagement_id=engagement_id, section_id=section_id or None, vendor_id=vendor_id, bill_id=bill_id,
                payee_employee_id=payee_employee_id, description=description.strip(), amount=amount, paid_source=paid_source, paid_by_user_id=paid_by,
                bank_account_id=bank_account_id, payment_method=payment_method or None,
                reference_no=(reference_no or "").strip() or None, receipt_file_id=receipt_file_id,
                notes=(notes or "").strip() or None, claim_status=claim,
                submitted_at=datetime.now(timezone.utc) if claim == "submitted" else None,
                idempotency_key=idempotency_key, created_by=actor.id, updated_by=actor.id)
    db.session.add(e)
    db.session.flush()
    if paid_source == "company_account":
        ledger.post(direction="debit", amount=amount, txn_date=expense_date, bank_account_id=bank_account_id,
                    category_id=cat.id, description=description.strip(), source_type="bill_payment" if bill_id else "expense",
                    source_id=e.id, engagement_id=engagement_id, vendor_id=vendor_id, employee_id=payee_employee_id,
                    payment_method=payment_method, reference_no=reference_no, proof_file_id=receipt_file_id, actor=actor)
    audit.record("create", "expense", e.id, module="expenses", actor=actor,
                 new={"expense_no": e.expense_no, "amount": amount, "paid_source": paid_source, "claim_status": claim})
    if claim == "submitted":
        _notify_claim(e)
    return e


def _notify_claim(e: Expense) -> None:
    from flask import url_for
    from app.services.notify import notify_admins
    who = db.session.get(User, e.paid_by_user_id)
    notify_admins("claim_submitted", f"Expense claim from {who.full_name if who else 'someone'}",
                  f"{e.description} — ₹{e.amount:,.2f}", link=url_for("expenses.detail", exp_id=e.id),
                  entity_type="expense", entity_id=e.id)


def submit_claim(e: Expense, actor) -> None:
    if e.claim_status != "unclaimed":
        raise ExpenseError("Only unclaimed personal expenses can be submitted.")
    e.claim_status, e.submitted_at = "submitted", datetime.now(timezone.utc)
    audit.record("submit_claim", "expense", e.id, module="expenses", actor=actor)
    _notify_claim(e)


def review(e: Expense, decision: str, note: str | None, actor) -> None:
    if e.status != "active" or e.claim_status not in ("submitted", "under_review"):
        raise ExpenseError("This claim isn't waiting for review.")
    others = db.session.scalar(select(func.count()).select_from(User).where(
        User.role == "admin", User.status == "active", User.id != actor.id))
    if e.paid_by_user_id == actor.id and others:
        raise ExpenseError("Another administrator should review your own claim.")
    if decision == "reject" and not (note or "").strip():
        raise ExpenseError("Give a reason for rejecting.")
    old = e.claim_status
    e.claim_status = "approved" if decision == "approve" else "rejected"
    e.reviewed_by, e.reviewed_at, e.review_note = actor.id, datetime.now(timezone.utc), (note or "").strip() or None
    audit.record("approve_claim" if decision == "approve" else "reject_claim", "expense", e.id, module="expenses",
                 actor=actor, old={"claim_status": old}, new={"claim_status": e.claim_status}, reason=e.review_note)
    from app.services.notify import notify
    from flask import url_for
    notify([e.paid_by_user_id], "claim_" + e.claim_status,
           f"Your expense claim {e.expense_no} was {'approved' if decision == 'approve' else 'rejected'}",
           e.review_note, link=url_for("me.claims") if _is_employee(e.paid_by_user_id) else url_for("expenses.detail", exp_id=e.id),
           entity_type="expense", entity_id=e.id)


def _is_employee(user_id) -> bool:
    u = db.session.get(User, user_id)
    return bool(u and u.role == "employee")


def cancel(e: Expense, reason: str, actor) -> None:
    if not reason.strip():
        raise ExpenseError("A reason is required.")
    if e.status != "active":
        raise ExpenseError("Already cancelled.")
    if e.claim_status == "reimbursed":
        raise ExpenseError("This claim was already reimbursed and can't be cancelled.")
    if e.paid_source == "company_account":
        t = db.session.scalar(select(Transaction).where(Transaction.source_id == e.id,
                                                        Transaction.source_type.in_(("expense", "bill_payment"))))
        if t is not None and t.status == "posted":
            ledger.reverse(t, f"Expense {e.expense_no} cancelled — {reason.strip()}", actor)
    e.status, e.cancel_reason = "cancelled", reason.strip()
    audit.record("cancel", "expense", e.id, module="expenses", actor=actor, reason=reason.strip())


def reimburse(payee_user_id, expense_ids: list, *, paid_date: date, bank_account_id, payment_method: str,
              reference_no: str | None, idempotency_key: str, actor, proof_file_id=None) -> Reimbursement:
    existing = db.session.scalar(select(Reimbursement).where(Reimbursement.idempotency_key == idempotency_key))
    if existing:
        return existing
    rows = db.session.scalars(select(Expense).where(Expense.id.in_(expense_ids)).with_for_update()).all()
    if not rows or len(rows) != len(set(expense_ids)):
        raise ExpenseError("Choose the claims to pay.")
    for e in rows:
        if e.paid_by_user_id != payee_user_id or e.status != "active" or e.claim_status not in ("approved", "reimbursement_pending"):
            raise ExpenseError(f"{e.expense_no} isn't an approved claim of this person.")
    total = sum((e.amount for e in rows), Decimal("0"))
    payee = db.session.get(User, payee_user_id)
    r = Reimbursement(payee_user_id=payee_user_id, paid_date=paid_date, amount=total, bank_account_id=bank_account_id,
                      payment_method=payment_method, reference_no=(reference_no or "").strip() or None,
                      proof_file_id=proof_file_id, idempotency_key=idempotency_key, created_by=actor.id)
    db.session.add(r)
    db.session.flush()
    for e in rows:
        db.session.add(ReimbursementItem(reimbursement_id=r.id, expense_id=e.id, amount=e.amount))
        e.claim_status = "reimbursed"
    emp = db.session.scalar(select(Employee).where(Employee.user_id == payee_user_id))
    txn = ledger.post(direction="debit", amount=total, txn_date=paid_date, bank_account_id=bank_account_id,
                      category_id=ledger.category("reimbursement").id,
                      description=f"Reimbursement to {payee.full_name} ({len(rows)} claim{'s' if len(rows) != 1 else ''})",
                      source_type="reimbursement", source_id=r.id, user_id=payee_user_id,
                      employee_id=emp.id if emp else None, payment_method=payment_method, reference_no=reference_no,
                      proof_file_id=proof_file_id, actor=actor)
    audit.record("reimburse", "reimbursement", r.id, module="expenses", actor=actor,
                 new={"payee": payee.full_name, "amount": total}, refs={"txn_no": txn.txn_no,
                                                                         "expenses": [e.expense_no for e in rows]})
    from app.services.notify import notify
    from flask import url_for
    notify([payee_user_id], "claim_reimbursed", f"₹{total:,.2f} reimbursed",
           f"{len(rows)} expense claim{'s' if len(rows) != 1 else ''} paid on {paid_date:%d-%m-%Y}.",
           link=url_for("me.claims") if payee.role == "employee" else url_for("expenses.index"),
           entity_type="reimbursement", entity_id=r.id)
    return r


def personal_summary() -> list[dict]:
    from sqlalchemy import text
    return [dict(r) for r in db.session.execute(text("""
        SELECT u.id, u.full_name, u.role, s.total_paid_personally, s.unclaimed, s.claimed_in_review,
               s.pending_reimbursement, s.reimbursed, s.rejected
        FROM v_personal_expense_summary s JOIN users u ON u.id = s.user_id
        ORDER BY u.role, u.full_name""")).mappings()]
