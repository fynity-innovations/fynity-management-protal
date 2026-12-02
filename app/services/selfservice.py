"""Numbers for the employee's own home page. Everything is filtered by the employee's id."""
from __future__ import annotations

from sqlalchemy import text

from app.extensions import db


def _scalar(sql: str, emp_id) -> int:
    try:
        return db.session.execute(text(sql), {"e": emp_id}).scalar() or 0
    except Exception:  # noqa: BLE001 — a missing optional module must never break the home page
        db.session.rollback()
        return 0


def home_summary(emp) -> dict:
    return {
        "open_tasks": _scalar("""SELECT count(*) FROM tasks t JOIN task_assignees a ON a.task_id = t.id
                                 WHERE a.employee_id = :e AND t.deleted_at IS NULL
                                   AND t.status NOT IN ('completed')""", emp.id),
        "payslip_count": _scalar("""SELECT count(*) FROM payslips WHERE employee_id = :e
                                    AND status IN ('published','paid')""", emp.id),
        "open_claims": _scalar("""SELECT count(*) FROM expenses x JOIN employees m ON m.user_id = x.paid_by_user_id
                                  WHERE m.id = :e AND x.status = 'active'
                                    AND x.claim_status IN ('submitted','under_review','approved','reimbursement_pending')""",
                               emp.id),
        "pending_leave": _scalar("""SELECT count(*) FROM leave_requests WHERE employee_id = :e AND status = 'pending'""",
                                 emp.id),
    }


# ------------------------------------------------------------------ engagement & pay summary (trainer + admin views)

def pay_summary(emp) -> dict:
    """Training duration, salary and per-assignment fees for one person.

    Shown on the trainer's own home page and on the admin's employee profile, so both always agree.
      * duration         = start (joining) date → expected end date
      * salary payable   = current monthly salary × months in that duration (part-months pro-rated by days / 30)
      * assignment fees  = agreed fee on each workshop / event / project / program assignment
      * paid             = paid payslips + payments recorded against this person in the ledger
    """
    from datetime import date
    from decimal import Decimal, ROUND_HALF_UP

    from app.services.payroll import current_structure
    from app.utils.dates import duration_label, months_between, today_ist

    today = today_ist()
    start, end = emp.joining_date, emp.expected_end_date
    s = current_structure(emp.id, min(today, end) if end else today) if start else None
    monthly = Decimal("0")
    if s is not None:
        monthly = sum((l.monthly_amount for l in s.lines if _is_earning(l.component_code)), Decimal("0"))
    months = days_left = None
    salary_total = None
    if start and end and end >= start:
        m, d = months_between(start, end)
        months, rest = m, d
        salary_total = (monthly * m + monthly * Decimal(rest) / Decimal(30)).quantize(Decimal("1"), ROUND_HALF_UP)
        days_left = max((end - today).days, 0) if today <= end else 0
    fees = db.session.execute(text("""
        SELECT e.id, e.type, e.code, e.title, e.status, e.start_date, e.end_date, m.role, m.agreed_fee,
               s.title AS section_title,
               coalesce((SELECT sum(t.amount) FROM transactions t WHERE t.employee_id = m.employee_id
                          AND t.engagement_id = e.id AND t.direction = 'debit' AND t.status = 'posted'
                          AND t.reversal_of_id IS NULL), 0) AS paid
        FROM engagement_members m JOIN engagements e ON e.id = m.engagement_id
        LEFT JOIN workshop_sections s ON s.id = m.section_id
        WHERE m.employee_id = :e AND m.removed_at IS NULL AND e.deleted_at IS NULL
        ORDER BY e.start_date DESC NULLS LAST"""), {"e": emp.id}).mappings().all()
    by_type: dict[str, Decimal] = {}
    for f in fees:
        if f["agreed_fee"]:
            by_type[f["type"]] = by_type.get(f["type"], Decimal("0")) + f["agreed_fee"]
    fee_total = sum(by_type.values(), Decimal("0"))
    salary_paid = Decimal(db.session.execute(text("""SELECT coalesce(sum(net_pay), 0) FROM payslips
        WHERE employee_id = :e AND status = 'paid'"""), {"e": emp.id}).scalar())
    other_paid = Decimal(db.session.execute(text("""SELECT coalesce(sum(amount), 0) FROM transactions
        WHERE employee_id = :e AND direction = 'debit' AND status = 'posted' AND reversal_of_id IS NULL
          AND source_type <> 'payslip'"""), {"e": emp.id}).scalar())
    total_payable = (salary_total or Decimal("0")) + fee_total
    return {
        "start": start, "end": end, "duration": duration_label(start, end) if start and end else "",
        "days_total": (end - start).days + 1 if start and end and end >= start else None,
        "days_left": days_left, "months": months, "monthly_salary": monthly, "salary_total": salary_total,
        "fees": fees, "fees_by_type": by_type, "fee_total": fee_total, "total_payable": total_payable,
        "salary_paid": salary_paid, "other_paid": other_paid, "paid": salary_paid + other_paid,
        "balance": max(total_payable - salary_paid - other_paid, Decimal("0")),
        "elapsed_pct": (min(100, max(0, round(((today - start).days + 1) * 100 / ((end - start).days + 1))))
                        if start and end and end >= start else None),
    }


def _is_earning(code: str) -> bool:
    from app.models import SalaryComponent
    c = db.session.get(SalaryComponent, code)
    return bool(c and c.kind == "earning" and code != "OTHER_EXP")


def my_work(emp) -> dict:
    """Everything assigned to this person, grouped: projects, workshops, programs, events, training sessions."""
    rows = db.session.execute(text("""
        SELECT m.role, m.agreed_fee, m.responsibilities, m.assigned_from, m.assigned_to,
               e.id, e.type, e.code, e.title, e.description, e.category, e.status, e.start_date, e.end_date,
               e.duration_days, e.location, e.delivery_mode, e.progress_pct, e.current_stage, e.participant_count,
               c.name AS client_name, co.full_name AS coordinator, s.title AS section_title,
               s.student_count AS section_students
        FROM engagement_members m JOIN engagements e ON e.id = m.engagement_id
        LEFT JOIN clients c ON c.id = e.client_id LEFT JOIN employees co ON co.id = e.coordinator_id
        LEFT JOIN workshop_sections s ON s.id = m.section_id
        WHERE m.employee_id = :e AND m.removed_at IS NULL AND e.deleted_at IS NULL
        ORDER BY (e.status IN ('completed','cancelled')), e.start_date NULLS LAST"""), {"e": emp.id}).mappings().all()
    sessions = db.session.execute(text("""
        SELECT s.id, s.title, s.branch, s.academic_year, s.student_count, s.start_date, s.end_date, s.duration_days,
               s.delivery_mode, s.status, e.code, e.title AS workshop_title, e.location, c.name AS client_name
        FROM workshop_sections s JOIN engagements e ON e.id = s.engagement_id
        LEFT JOIN clients c ON c.id = e.client_id
        WHERE s.deleted_at IS NULL AND e.deleted_at IS NULL AND (s.trainer_id = :e OR s.id IN (
              SELECT section_id FROM engagement_members WHERE employee_id = :e AND removed_at IS NULL
              AND section_id IS NOT NULL))
        ORDER BY s.start_date NULLS LAST"""), {"e": emp.id}).mappings().all()
    groups = {t: [r for r in rows if r["type"] == t] for t in ("project", "workshop", "program", "event")}
    return {"groups": groups, "sessions": sessions, "count": len(rows)}
