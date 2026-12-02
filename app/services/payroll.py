"""Salary structures, monthly payroll runs and payslips (PRD §8.4).

* A salary revision is a new salary_structures row from a date; earlier payslips are never touched.
* Generating a month creates DRAFT payslips from each active employee's structure; admins adjust lines
  (incentive, LOP, TDS, other expenses) before publishing.
* Publishing assigns the payslip number, freezes an employee snapshot, renders and stores the PDF, and tells
  the employee (the notification never contains the amount). The DB trigger blocks later edits.
* Marking paid posts the salary debit to the ledger exactly once.
"""
from __future__ import annotations

import calendar
import hashlib
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select

from app.extensions import db
from app.models import (Employee, EmployeeBankAccount, EmployeeIdentity, File, PayrollRun, Payslip, PayslipLine,
                        SalaryComponent, SalaryStructure, SalaryStructureLine, Transaction)
from app.services import audit, ledger
from app.services.numbering import next_number
from app.utils.money import amount_in_words


class PayrollError(ValueError):
    pass


def _d(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.01"))


def month_bounds(month: date) -> tuple[date, date]:
    first = month.replace(day=1)
    return first, first.replace(day=calendar.monthrange(first.year, first.month)[1])


def components(active_only=True) -> list[SalaryComponent]:
    stmt = select(SalaryComponent).order_by(SalaryComponent.sort_order)
    if active_only:
        stmt = stmt.where(SalaryComponent.is_active.is_(True))
    return db.session.scalars(stmt).all()


# ------------------------------------------------------------------ salary structures

def current_structure(emp_id, on: date) -> SalaryStructure | None:
    return db.session.scalars(select(SalaryStructure).where(
        SalaryStructure.employee_id == emp_id, SalaryStructure.effective_from <= on,
        (SalaryStructure.effective_to.is_(None)) | (SalaryStructure.effective_to >= on))
        .order_by(SalaryStructure.effective_from.desc())).first()


def set_structure(emp: Employee, effective_from: date, amounts: dict[str, Decimal], reason: str | None,
                  actor) -> SalaryStructure:
    amounts = {k: _d(v) for k, v in amounts.items() if v not in (None, "") and _d(v) > 0}
    if not amounts:
        raise PayrollError("Enter at least one salary amount.")
    if db.session.scalar(select(SalaryStructure.id).where(SalaryStructure.employee_id == emp.id,
                                                          SalaryStructure.effective_from == effective_from)):
        raise PayrollError("A salary revision already starts on that date.")
    later = db.session.scalar(select(SalaryStructure.id).where(SalaryStructure.employee_id == emp.id,
                                                               SalaryStructure.effective_from > effective_from))
    if later:
        raise PayrollError("A later revision already exists; revisions must be added in date order.")
    prev = current_structure(emp.id, effective_from)
    if prev is not None:
        from datetime import timedelta
        prev.effective_to = effective_from - timedelta(days=1)
    earn = sum(v for k, v in amounts.items() if db.session.get(SalaryComponent, k).kind == "earning")
    s = SalaryStructure(employee_id=emp.id, effective_from=effective_from, ctc_annual=earn * 12, reason=reason,
                        created_by=actor.id)
    db.session.add(s)
    db.session.flush()
    for code, amt in amounts.items():
        db.session.add(SalaryStructureLine(structure_id=s.id, component_code=code, monthly_amount=amt))
    from app.models import EmploymentHistory
    db.session.add(EmploymentHistory(employee_id=emp.id, change_type="salary_revision", effective_date=effective_from,
                                     reason=reason, created_by=actor.id))   # amounts stay out of the history text
    audit.record("salary_revision", "employee", emp.id, module="payroll", actor=actor,
                 refs={"structure_id": s.id, "effective_from": effective_from})
    return s


# ------------------------------------------------------------------ runs & drafts

def _snapshot(emp: Employee) -> dict:
    ident = db.session.get(EmployeeIdentity, emp.id)
    bank = db.session.scalar(select(EmployeeBankAccount).where(EmployeeBankAccount.employee_id == emp.id,
                                                               EmployeeBankAccount.is_primary.is_(True),
                                                               EmployeeBankAccount.deleted_at.is_(None)))
    return {"name": emp.full_name, "employee_code": emp.employee_code, "designation": emp.designation,
            "department": emp.department, "joining_date": emp.joining_date.isoformat() if emp.joining_date else None,
            "work_location": emp.work_location, "bank_name": bank.bank_name if bank else None,
            "bank_account_display": f"XXXXXX{bank.account_last4}" if bank else None,
            "pan_masked": ident.pan_masked if ident else None}


def generate_month(month: date, actor) -> tuple[PayrollRun, int]:
    first, last = month_bounds(month)
    run = db.session.scalar(select(PayrollRun).where(PayrollRun.period_month == first))
    if run is None:
        run = PayrollRun(period_month=first, created_by=actor.id)
        db.session.add(run)
        db.session.flush()
    created = 0
    emps = db.session.scalars(select(Employee).where(Employee.status == "active", Employee.deleted_at.is_(None))).all()
    for emp in emps:
        if db.session.scalar(select(Payslip.id).where(Payslip.employee_id == emp.id, Payslip.period_start == first,
                                                      Payslip.status != "void")):
            continue
        s = current_structure(emp.id, last)
        if s is None:
            continue
        p = Payslip(employee_id=emp.id, payroll_run_id=run.id, salary_structure_id=s.id, period_start=first,
                    period_end=last, working_days=Decimal(last.day), paid_days=Decimal(last.day),
                    employee_snapshot=_snapshot(emp), gross_earnings=0, total_deductions=0, net_pay=0,
                    created_by=actor.id, updated_by=actor.id)
        db.session.add(p)
        db.session.flush()
        lines = {ln.component_code: ln.monthly_amount for ln in db.session.scalars(
            select(SalaryStructureLine).where(SalaryStructureLine.structure_id == s.id))}
        set_lines(p, lines)
        created += 1
    audit.record("generate_payroll", "payroll_run", run.id, module="payroll", actor=actor,
                 new={"month": first.isoformat(), "payslips_created": created})
    return run, created


def set_lines(p: Payslip, amounts: dict[str, Decimal]) -> None:
    if p.status != "draft":
        raise PayrollError("Published payslips can't be changed. Void it and create a new one.")
    for ln in list(db.session.scalars(select(PayslipLine).where(PayslipLine.payslip_id == p.id))):
        db.session.delete(ln)
    db.session.flush()
    gross = ded = Decimal("0")
    for seq, comp in enumerate(components(active_only=False), 1):
        amt = _d(amounts.get(comp.code))
        if amt < 0:
            raise PayrollError(f"{comp.name} can't be negative.")
        if amt == 0 and comp.code not in ("SALARY", "TDS"):
            continue
        db.session.add(PayslipLine(payslip_id=p.id, component_code=comp.code, label=comp.name, kind=comp.kind,
                                   amount=amt, seq=seq))
        if comp.kind == "earning":
            gross += amt
        else:
            ded += amt
    if ded > gross:
        raise PayrollError("Deductions can't be more than gross earnings.")
    p.gross_earnings, p.total_deductions, p.net_pay = gross, ded, gross - ded
    p.net_pay_in_words = amount_in_words(p.net_pay)


def update_draft(p: Payslip, amounts: dict, paid_days, lop_days, actor) -> None:
    if p.status != "draft":
        raise PayrollError("Published payslips can't be changed.")
    p.paid_days = Decimal(str(paid_days)) if paid_days not in (None, "") else p.paid_days
    p.lop_days = Decimal(str(lop_days or 0))
    p.employee_snapshot = _snapshot(db.session.get(Employee, p.employee_id))
    set_lines(p, amounts)
    p.updated_by = actor.id
    audit.record("update_draft", "payslip", p.id, module="payroll", actor=actor)


# ------------------------------------------------------------------ publish / pay / void

def render_pdf(p: Payslip) -> bytes:
    from types import SimpleNamespace

    from flask import render_template
    from weasyprint import HTML

    from app.services.invoice_pdf import company_context
    snap = dict(p.employee_snapshot or {})
    if snap.get("joining_date"):
        snap["joining_date"] = date.fromisoformat(snap["joining_date"])
    lines = db.session.scalars(select(PayslipLine).where(PayslipLine.payslip_id == p.id).order_by(PayslipLine.seq)).all()
    ctx = SimpleNamespace(payslip_no=p.payslip_no, period_start=p.period_start, payment_date=p.payment_date,
                          paid_days=p.paid_days, lop_days=p.lop_days, employee_snapshot=SimpleNamespace(**snap),
                          lines=lines, gross_earnings=p.gross_earnings, total_deductions=p.total_deductions,
                          net_pay=p.net_pay)
    return HTML(string=render_template("pdf/payslip.html", company=company_context(), payslip=ctx)).write_pdf()


def _store_pdf(p: Payslip, actor) -> None:
    from app.services.storage import backend
    data = render_pdf(p)
    key = f"payslips/{p.period_start:%Y/%m}/{p.payslip_no}-{uuid.uuid4().hex[:8]}.pdf"
    backend().put(key, data, "application/pdf")
    f = File(storage_key=key, original_name=f"{p.payslip_no}.pdf", mime_type="application/pdf", size_bytes=len(data),
             sha256=hashlib.sha256(data).hexdigest(), sensitivity="restricted", uploaded_by=actor.id)
    db.session.add(f)
    db.session.flush()
    p.pdf_file_id = f.id


def publish(p: Payslip, actor, payment_date: date | None = None) -> None:
    locked = db.session.scalar(select(Payslip).where(Payslip.id == p.id).with_for_update())
    if locked.status != "draft":
        raise PayrollError("Already published.")
    if locked.net_pay <= 0:
        raise PayrollError("Net pay must be more than zero.")
    locked.payslip_no = next_number("PAYSLIP")
    locked.payment_date = payment_date or locked.payment_date
    locked.employee_snapshot = _snapshot(db.session.get(Employee, locked.employee_id))
    _store_pdf(locked, actor)
    locked.status, locked.published_at, locked.published_by = "published", datetime.now(timezone.utc), actor.id
    audit.record("publish", "payslip", locked.id, module="payroll", actor=actor, refs={"payslip_no": locked.payslip_no})
    emp = db.session.get(Employee, locked.employee_id)
    if emp.user_id:
        from flask import url_for
        from app.services.notify import notify
        notify([emp.user_id], "payslip_published", f"Your payslip for {locked.period_start:%B %Y} is ready",
               "Open the portal to view or download it.", link=url_for("me.payslips"),
               entity_type="payslip", entity_id=locked.id, email=False)
    email_payslip(locked, emp, actor)


def email_payslip(p: Payslip, emp: Employee, actor):
    """Automatic payslip email with the PDF (Settings → Automatic emails → Payslips)."""
    from app.services import outbox
    if not emp.email or emp.email.endswith("fynity.invalid"):
        return None
    subject, message = outbox.preset("payslip", payslip=p, name=emp.full_name)
    try:
        attachment = outbox.payslip_attachment(p)
    except outbox.OutboxError:
        attachment = None
    return outbox.send(to=emp.email, subject=subject, message=message, kind="payslip", trigger="auto",
                       category="payslip", attachments=[attachment] if attachment else None,
                       facts=[("Pay period", f"{p.period_start:%B %Y}"), ("Payslip number", p.payslip_no or "—")],
                       actor=actor, employee_id=emp.id, payslip_id=p.id)


def email_salary_paid(p: Payslip, emp: Employee, actor):
    """'Your salary has been paid' (no amounts in the email — they're on the payslip in the portal)."""
    from app.services import outbox
    from app.utils.params import absolute_url
    if not emp.email or emp.email.endswith("fynity.invalid"):
        return None
    first = emp.full_name.split()[0] if emp.full_name else "there"
    message = (f"Dear {first},\n\nYour salary for {p.period_start:%B %Y} has been paid"
               + (f" on {p.payment_date:%d %b %Y}" if p.payment_date else "") + ". "
               "It may take a few hours to reflect in your bank account.\n\n"
               "Your payslip is available in the Fynity Portal under “My payslips”.")
    return outbox.send(to=emp.email, subject=f"Salary paid for {p.period_start:%B %Y}", message=message,
                       kind="payslip", trigger="auto", category="salary_paid",
                       facts=[("Pay period", f"{p.period_start:%B %Y}"), ("Payslip number", p.payslip_no or "—")],
                       actor=actor, employee_id=emp.id, payslip_id=p.id,
                       button=("View my payslips", absolute_url("me.payslips")) if emp.user_id else None)


def mark_paid(p: Payslip, *, payment_date: date, bank_account_id, payment_method: str, reference_no: str | None,
              actor) -> Transaction:
    if p.status != "published":
        raise PayrollError("Only published, unpaid payslips can be marked paid.")
    emp = db.session.get(Employee, p.employee_id)
    t = ledger.post(direction="debit", amount=p.net_pay, txn_date=payment_date, bank_account_id=bank_account_id,
                    category_id=ledger.category("salary").id,
                    description=f"Salary {p.period_start:%b %Y} — {emp.full_name} ({p.payslip_no})",
                    source_type="payslip", source_id=p.id, employee_id=emp.id, user_id=emp.user_id,
                    payment_method=payment_method, reference_no=reference_no, actor=actor)
    p.status = "paid"
    p.bank_account_id, p.payment_method, p.reference_no = bank_account_id, payment_method, reference_no
    if p.payment_date is None:
        p.payment_date = payment_date         # allowed: only status/payment fields change after publish
    audit.record("mark_paid", "payslip", p.id, module="payroll", actor=actor, refs={"txn_no": t.txn_no})
    email_salary_paid(p, emp, actor)
    return t


def void(p: Payslip, reason: str, actor) -> None:
    if not reason.strip():
        raise PayrollError("A reason is required.")
    if p.status == "paid":
        raise PayrollError("Paid payslips can't be voided — the salary has left the bank.")
    if p.status == "void":
        raise PayrollError("Already void.")
    p.status, p.void_reason = "void", reason.strip()
    audit.record("void", "payslip", p.id, module="payroll", actor=actor, reason=reason.strip())
