"""Daily automated reminders (PRD §21.3). Run once a day: `flask send-reminders` (cron / Render cron job).

Each reminder has a unique key in reminder_log, so running the job twice in a day never sends duplicates.
"""
from __future__ import annotations

from datetime import date, timedelta

from flask import url_for
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app.extensions import db
from app.models import ReminderLog
from app.services.notify import notify, notify_admins
from app.utils.dates import today_ist

ENG_EP = {"project": "projects", "workshop": "workshops", "program": "programs", "event": "events"}


def _once(key: str) -> bool:
    """True the first time a key is seen (atomic)."""
    res = db.session.execute(insert(ReminderLog).values(reminder_key=key).on_conflict_do_nothing()
                             .returning(ReminderLog.reminder_key))
    return res.first() is not None


def run_daily(today: date | None = None) -> dict[str, int]:
    today = today or today_ist()
    sent = {k: 0 for k in ("payment_due", "invoice_overdue", "engagement_ending", "workshop_tomorrow",
                           "claims_waiting", "payroll", "task_overdue")}

    for r in db.session.execute(text("""
            SELECT p.id, p.name, p.balance, p.expected_date, e.id AS eid, e.type, e.code, e.title
            FROM v_payment_phase_status p JOIN engagements e ON e.id = p.engagement_id
            WHERE p.balance > 0 AND NOT p.is_cancelled AND e.deleted_at IS NULL AND p.expected_date = :d"""),
            {"d": today + timedelta(days=7)}).mappings():
        if _once(f"payment_due:{r.id}:{today}"):
            notify_admins("payment_due", f"Payment due in 7 days: {r.code}", f"{r.name} — ₹{r.balance:,.0f}",
                          link=url_for(f"{ENG_EP[r.type]}.detail", eng_id=r.eid, tab="payments"), email=True)
            sent["payment_due"] += 1

    for r in db.session.execute(text("""
            SELECT i.id, i.invoice_no, i.bill_to_name, b.balance_due, i.due_date FROM invoices i
            JOIN v_invoice_balance b ON b.id = i.id WHERE b.is_overdue AND i.source = 'portal'
              AND (current_date - i.due_date) IN (1, 7, 15, 30, 60)""")).mappings():
        if _once(f"invoice_overdue:{r.id}:{today}"):
            notify_admins("invoice_overdue", f"Overdue invoice {r.invoice_no}",
                          f"{r.bill_to_name} — ₹{r.balance_due:,.0f} was due {r.due_date:%d-%m-%Y}",
                          link=url_for("invoices.detail", inv_id=r.id))
            sent["invoice_overdue"] += 1

    for r in db.session.execute(text("""
            SELECT id, type, code, title, end_date FROM engagements WHERE deleted_at IS NULL
              AND status IN ('active','upcoming') AND end_date = :d"""), {"d": today + timedelta(days=3)}).mappings():
        if _once(f"engagement_ending:{r.id}:{today}"):
            notify_admins("engagement_ending", f"{r.code} ends in 3 days", r.title,
                          link=url_for(f"{ENG_EP[r.type]}.detail", eng_id=r.id), email=False)
            sent["engagement_ending"] += 1

    for r in db.session.execute(text("""
            SELECT e.id, e.code, e.title, e.location FROM engagements e WHERE e.deleted_at IS NULL AND e.type = 'workshop'
              AND e.status <> 'cancelled' AND e.start_date = :d"""), {"d": today + timedelta(days=1)}).mappings():
        if _once(f"workshop_tomorrow:{r.id}:{today}"):
            notify_admins("workshop_tomorrow", f"Workshop starts tomorrow: {r.code}", f"{r.title} · {r.location or ''}",
                          link=url_for("workshops.detail", eng_id=r.id), email=False)
            trainers = db.session.execute(text("""SELECT DISTINCT m.user_id FROM engagement_members x
                JOIN employees m ON m.id = x.employee_id WHERE x.engagement_id = :e AND x.removed_at IS NULL
                AND m.user_id IS NOT NULL"""), {"e": r.id}).scalars().all()
            notify(trainers, "workshop_tomorrow", f"Your workshop starts tomorrow: {r.title}", r.location,
                   link=url_for("me.index"))
            sent["workshop_tomorrow"] += 1

    waiting = db.session.execute(text("""SELECT count(*) FROM expenses WHERE status='active'
              AND claim_status IN ('submitted','under_review') AND submitted_at < now() - interval '2 days'""")).scalar()
    if waiting and _once(f"claims_waiting:{today}"):
        notify_admins("claims_waiting", f"{waiting} expense claim(s) waiting more than 2 days",
                      link=url_for("expenses.index", claim="pending"), email=False)
        sent["claims_waiting"] += 1

    if today.day >= 25:
        month = today.replace(day=1)
        missing = db.session.execute(text("""SELECT count(*) FROM employees e WHERE e.status='active'
              AND EXISTS (SELECT 1 FROM salary_structures s WHERE s.employee_id = e.id)
              AND NOT EXISTS (SELECT 1 FROM payslips p WHERE p.employee_id = e.id AND p.period_start = :m
                              AND p.status <> 'void')"""), {"m": month}).scalar()
        if missing and _once(f"payroll:{month}:{today}"):
            notify_admins("payslip_not_generated", f"Payslips for {month:%B} not generated for {missing} people",
                          link=url_for("payroll.index"))
            sent["payroll"] += 1

    for r in db.session.execute(text("""
            SELECT t.id, t.title, t.due_date, array_agg(m.user_id) users FROM tasks t
            JOIN task_assignees a ON a.task_id = t.id JOIN employees m ON m.id = a.employee_id
            WHERE t.deleted_at IS NULL AND t.status NOT IN ('completed') AND t.due_date = :d - 1
            GROUP BY t.id"""), {"d": today}).mappings():
        if _once(f"task_overdue:{r.id}"):
            notify([u for u in r.users if u], "task_overdue", f"Task overdue: {r.title}",
                   f"It was due {r.due_date:%d-%m-%Y}.", link=url_for("me.tasks"), email=False)
            sent["task_overdue"] += 1
    return sent
