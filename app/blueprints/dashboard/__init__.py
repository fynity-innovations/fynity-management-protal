"""Admin dashboard. Step 2: a placeholder overview; real figures arrive with each module."""
from __future__ import annotations

from flask import Blueprint, render_template, url_for
from sqlalchemy import func, select

from app.extensions import db
from app.models import ActivityLog, User
from app.security.decorators import require_admin

bp = Blueprint("dashboard", __name__, url_prefix="/dashboard")
bp.before_request(require_admin)


@bp.get("/")
def index():
    admins = db.session.scalars(select(User).where(User.role == "admin").order_by(User.full_name)).all()
    employees = db.session.scalar(select(func.count()).select_from(User).where(User.role == "employee")) or 0
    recent = db.session.scalars(select(ActivityLog).order_by(ActivityLog.occurred_at.desc()).limit(8)).all()
    names = dict(db.session.execute(select(User.id, User.full_name)).all())
    from sqlalchemy import text
    from app.services import engagements as eng_svc
    overall = eng_svc.dashboard(None)
    by_type = {t: eng_svc.dashboard(t) for t in eng_svc.TYPES}
    bank_total = db.session.scalar(text("SELECT coalesce(sum(balance), 0) FROM v_bank_balances v "
                                        "JOIN bank_accounts b ON b.id = v.id WHERE b.is_active")) or 0
    from app.services import reports as rep_svc
    from app.services.work import latest_announcements
    from app.utils.dates import today_ist
    from datetime import timedelta
    end = today_ist()
    start = (end.replace(day=1) - timedelta(days=150)).replace(day=1)
    monthly = rep_svc.monthly(start, end).chart
    top = max([max(a, b) for _, a, b in monthly] + [1])
    chart = [(lbl, a, b, float(a) / float(top), float(b) / float(top)) for lbl, a, b in monthly]
    approvals = db.session.execute(text("""
        SELECT (SELECT count(*) FROM employee_applications WHERE status='pending_approval') applications,
               (SELECT count(*) FROM expenses WHERE status='active' AND claim_status IN ('submitted','under_review')) claims,
               (SELECT count(*) FROM leave_requests WHERE status='pending') leave,
               (SELECT count(*) FROM tasks WHERE deleted_at IS NULL AND status='under_review') tasks_review,
               (SELECT count(*) FROM v_invoice_balance WHERE is_overdue) overdue_invoices,
               (SELECT coalesce(sum(balance_due),0) FROM v_invoice_balance WHERE is_overdue) overdue_amount,
               (SELECT count(*) FROM tasks WHERE deleted_at IS NULL AND status <> 'completed' AND due_date < current_date) overdue_tasks
        """)).mappings().one()
    exp = db.session.execute(text("""
        SELECT coalesce(e.type, 'fynity') AS bucket, coalesce(sum(x.amount), 0) AS total,
               coalesce(sum(x.amount) FILTER (WHERE x.expense_date >= date_trunc('month', current_date)), 0) AS month,
               count(*) AS n
        FROM expenses x LEFT JOIN engagements e ON e.id = x.engagement_id
        WHERE x.status = 'active' GROUP BY 1""")).mappings().all()
    exp_by = {r["bucket"]: r for r in exp}
    salaries = db.session.execute(text("""SELECT coalesce(sum(net_pay), 0) AS total,
        coalesce(sum(net_pay) FILTER (WHERE payment_date >= date_trunc('month', current_date)), 0) AS month
        FROM payslips WHERE status = 'paid'""")).mappings().one()
    expense_boxes = [("All expenses", sum((r["total"] for r in exp), 0), sum((r["month"] for r in exp), 0),
                      url_for("expenses.index"), "all")]
    for key, label, link in (("fynity", "Fynity / office", url_for("expenses.index", group="exp_business")),
                             ("workshop", "Workshops", url_for("expenses.index", group="exp_project")),
                             ("project", "Projects", url_for("expenses.index", group="exp_project")),
                             ("program", "Programs", url_for("expenses.index", group="exp_project")),
                             ("event", "Events", url_for("expenses.index", group="exp_project"))):
        r = exp_by.get(key)
        expense_boxes.append((label, r["total"] if r else 0, r["month"] if r else 0, link, key))
    expense_boxes.append(("Salaries paid", salaries["total"], salaries["month"], url_for("payroll.index"), "salary"))
    # profit at a glance: every live project / workshop / program / event
    from app.models import Engagement
    from app.services import centres
    live = db.session.scalars(select(Engagement).where(
        Engagement.deleted_at.is_(None), Engagement.archived_at.is_(None),
        Engagement.status.in_(("upcoming", "active", "on_hold", "completed")))
        .order_by(Engagement.start_date.desc().nullslast()).limit(12)).all()
    profit_rows = [(e, centres.summary(e)["total"]) for e in live]
    from app.blueprints.calendar import month_items
    soon = month_items(end, end + timedelta(days=30))
    schedule = [(d, items) for d, items in sorted(soon.items())]
    return render_template("dashboard/index.html", expense_boxes=expense_boxes, schedule=schedule, today=end,
                           admins=admins, employee_count=employees, recent=recent,
                           chart=chart, approvals=approvals, announcements=latest_announcements("admin"),
                           user_names=names, overall=overall, by_type=by_type, bank_total=bank_total,
                           upcoming=eng_svc.upcoming_payments(None), types=eng_svc.TYPES,
                           profit_rows=profit_rows)
