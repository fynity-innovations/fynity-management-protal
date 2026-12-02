"""Reports (PRD §18). Each report returns plain tables so the same data feeds the screen, CSV, Excel and print.

Money rules (PRD §25):
  * cash basis    = ledger entries (reversals cancel automatically: same category, opposite direction)
  * invoiced basis = issued invoices (not cancelled) by invoice date
  * contract value, invoiced, received and pending are always separate columns
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text

from app.extensions import db
from app.utils.dates import today_ist

PRESETS = [("this_month", "This month"), ("last_month", "Last month"), ("this_quarter", "This quarter"),
           ("this_fy", "This financial year"), ("last_fy", "Last financial year"), ("today", "Today"),
           ("this_week", "This week"), ("custom", "Custom range")]


@dataclass
class Table:
    title: str
    columns: list[str]
    rows: list[list] = field(default_factory=list)
    money: set[int] = field(default_factory=set)        # column indexes holding ₹ amounts
    total_row: list | None = None


@dataclass
class Report:
    key: str
    title: str
    description: str
    tables: list[Table]
    chart: list[tuple[str, Decimal, Decimal]] | None = None   # (label, a, b) for a two-series bar chart
    chart_labels: tuple[str, str] = ("", "")


def period(preset: str, start: str | None = None, end: str | None = None) -> tuple[date, date, str]:
    t = today_ist()
    fy = t.year if t.month >= 4 else t.year - 1
    if preset == "today":
        return t, t, "Today"
    if preset == "this_week":
        s = t - timedelta(days=t.weekday())
        return s, s + timedelta(days=6), "This week"
    if preset == "last_month":
        e = t.replace(day=1) - timedelta(days=1)
        return e.replace(day=1), e, e.strftime("%B %Y")
    if preset == "this_quarter":
        # FY quarters (Apr–Jun, Jul–Sep, Oct–Dec, Jan–Mar) line up with calendar quarters
        s = date(t.year, (t.month - 1) // 3 * 3 + 1, 1)
        nxt = date(s.year + (s.month == 10), (s.month + 3 - 1) % 12 + 1, 1)
        return s, nxt - timedelta(days=1), "This quarter"
    if preset == "this_fy":
        return date(fy, 4, 1), date(fy + 1, 3, 31), f"FY {fy}-{str(fy + 1)[2:]}"
    if preset == "last_fy":
        return date(fy - 1, 4, 1), date(fy, 3, 31), f"FY {fy - 1}-{str(fy)[2:]}"
    if preset == "custom" and start and end:
        try:
            s, e = date.fromisoformat(start), date.fromisoformat(end)
            if s <= e:
                return s, e, f"{s:%d-%m-%Y} to {e:%d-%m-%Y}"
        except ValueError:
            pass
    s = t.replace(day=1)
    return s, (s.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1), s.strftime("%B %Y")


def _q(sql: str, **params):
    return db.session.execute(text(sql), params).mappings().all()


def _sum(rows, key) -> Decimal:
    return sum((Decimal(str(r[key] or 0)) for r in rows), Decimal("0"))


# ------------------------------------------------------------------ financial

def monthly(s: date, e: date) -> Report:
    rows = _q("""
        WITH m AS (SELECT generate_series(date_trunc('month', CAST(:s AS date)), date_trunc('month', CAST(:e AS date)),
                                          interval '1 month')::date AS month),
        led AS (SELECT date_trunc('month', t.txn_date)::date AS month,
                       sum(CASE WHEN c.direction='credit' AND c.is_operating THEN
                                 (CASE WHEN t.direction='credit' THEN t.amount ELSE -t.amount END) ELSE 0 END) AS income,
                       sum(CASE WHEN c.direction='debit' AND c.is_operating THEN
                                 (CASE WHEN t.direction='debit' THEN t.amount ELSE -t.amount END) ELSE 0 END) AS spend,
                       sum(CASE WHEN t.direction='credit' THEN t.amount ELSE -t.amount END) AS net
                FROM transactions t JOIN finance_categories c ON c.id = t.category_id
                WHERE t.txn_date BETWEEN :s AND :e GROUP BY 1),
        inv AS (SELECT date_trunc('month', invoice_date)::date AS month, sum(total_amount) AS invoiced FROM invoices
                WHERE status NOT IN ('draft','cancelled') AND source = 'portal' AND invoice_date BETWEEN :s AND :e GROUP BY 1)
        SELECT m.month, coalesce(inv.invoiced,0) invoiced, coalesce(led.income,0) income, coalesce(led.spend,0) spend,
               coalesce(led.income,0) - coalesce(led.spend,0) profit, coalesce(led.net,0) net
        FROM m LEFT JOIN led USING (month) LEFT JOIN inv USING (month) ORDER BY m.month""", s=s, e=e)
    t = Table("Month by month", ["Month", "Invoiced", "Cash income", "Operating spend", "Cash profit", "Net bank movement"],
              money={1, 2, 3, 4, 5})
    t.rows = [[r["month"].strftime("%b %Y"), r["invoiced"], r["income"], r["spend"], r["profit"], r["net"]] for r in rows]
    t.total_row = ["Total", _sum(rows, "invoiced"), _sum(rows, "income"), _sum(rows, "spend"), _sum(rows, "profit"), _sum(rows, "net")]
    return Report("monthly", "Monthly income & expenses",
                  "Cash income and operating spend come from the ledger. Invoiced shows bills raised, not money received.",
                  [t], chart=[(r[0], r[2], r[3]) for r in t.rows], chart_labels=("Cash income", "Operating spend"))


def pnl(s: date, e: date) -> Report:
    cats = _q("""
        SELECT c.name, c.direction, c.is_operating,
               sum(CASE WHEN t.direction = c.direction THEN t.amount ELSE -t.amount END) AS amount
        FROM transactions t JOIN finance_categories c ON c.id = t.category_id
        WHERE t.txn_date BETWEEN :s AND :e GROUP BY c.name, c.direction, c.is_operating
        HAVING sum(CASE WHEN t.direction = c.direction THEN t.amount ELSE -t.amount END) <> 0
        ORDER BY c.direction, amount DESC""", s=s, e=e)
    personal = _q("""SELECT c.name, sum(x.amount) amount FROM expenses x JOIN finance_categories c ON c.id = x.category_id
                     WHERE x.status='active' AND x.paid_source <> 'company_account' AND x.claim_status <> 'rejected'
                       AND x.expense_date BETWEEN :s AND :e GROUP BY c.name ORDER BY 2 DESC""", s=s, e=e)
    invoiced = _q("""SELECT coalesce(sum(taxable_amount),0) amt FROM invoices WHERE status NOT IN ('draft','cancelled')
                     AND invoice_date BETWEEN :s AND :e""", s=s, e=e)[0]["amt"]
    income = sum((r["amount"] for r in cats if r["direction"] == "credit" and r["is_operating"]), Decimal("0"))
    spend = sum((r["amount"] for r in cats if r["direction"] == "debit" and r["is_operating"]), Decimal("0"))
    personal_total = _sum(personal, "amount")
    t1 = Table("Operating profit", ["Line", "Cash basis", "Invoiced basis"], money={1, 2})
    t1.rows = [["Revenue", income, invoiced],
               ["Operating expenses (company paid)", spend, spend],
               ["Expenses paid personally by founders / staff", personal_total, personal_total],
               ["Operating profit", income - spend - personal_total, invoiced - spend - personal_total]]
    rev = invoiced or Decimal("0")
    t1.rows.append(["Profit margin", f"{round((income - spend - personal_total) / income * 100, 1)}%" if income else "—",
                    f"{round((rev - spend - personal_total) / rev * 100, 1)}%" if rev else "—"])
    t2 = Table("By category (ledger, reversals netted)", ["Category", "Type", "Operating?", "Amount"], money={3})
    t2.rows = [[r["name"], "Income" if r["direction"] == "credit" else "Expense", "Yes" if r["is_operating"] else "No",
                r["amount"]] for r in cats]
    t3 = Table("Paid personally (not in the ledger until reimbursed)", ["Category", "Amount"], money={1},
               rows=[[r["name"], r["amount"]] for r in personal])
    return Report("pnl", "Profit & loss",
                  "Operating profit = revenue − operating expenses. Founder contributions, drawings, refunds and "
                  "reimbursement payouts are excluded (non-operating). Pending invoices are never counted as cash.",
                  [t1, t2, t3])


def receivables(s: date, e: date) -> Report:
    rows = _q("""
        SELECT i.invoice_no, i.bill_to_name, i.invoice_date, i.due_date, b.total_amount, b.amount_received, b.balance_due,
               greatest(current_date - coalesce(i.due_date, i.invoice_date), 0) AS days
        FROM invoices i JOIN v_invoice_balance b ON b.id = i.id
        WHERE i.status IN ('issued','partially_paid') ORDER BY days DESC""")
    buckets = {"Not due": Decimal("0"), "1–30 days": Decimal("0"), "31–60 days": Decimal("0"),
               "61–90 days": Decimal("0"), "90+ days": Decimal("0")}
    for r in rows:
        overdue = r["due_date"] and r["due_date"] < today_ist()
        d = r["days"] if overdue else 0
        k = "Not due" if not overdue else "1–30 days" if d <= 30 else "31–60 days" if d <= 60 else "61–90 days" if d <= 90 else "90+ days"
        buckets[k] += r["balance_due"]
    t1 = Table("Ageing", ["Bucket", "Outstanding"], money={1}, rows=[[k, v] for k, v in buckets.items()],
               total_row=["Total", sum(buckets.values(), Decimal("0"))])
    t2 = Table("Open invoices", ["Invoice", "Client", "Date", "Due", "Total", "Received", "Balance", "Days overdue"],
               money={4, 5, 6})
    t2.rows = [[r["invoice_no"], r["bill_to_name"], r["invoice_date"], r["due_date"], r["total_amount"],
                r["amount_received"], r["balance_due"], r["days"] if r["due_date"] and r["due_date"] < today_ist() else 0]
               for r in rows]
    phases = _q("""
        SELECT e.code, e.title, p.name, p.expected_date, p.balance FROM v_payment_phase_status p
        JOIN engagements e ON e.id = p.engagement_id
        WHERE p.balance > 0 AND NOT p.is_cancelled AND e.deleted_at IS NULL AND e.status <> 'cancelled'
          AND NOT EXISTS (SELECT 1 FROM invoices i WHERE i.payment_phase_id = p.id AND i.status <> 'cancelled')
        ORDER BY p.expected_date NULLS LAST""")
    t3 = Table("Payment phases not invoiced yet", ["Code", "Engagement", "Phase", "Due", "Balance"], money={4},
               rows=[[r["code"], r["title"], r["name"], r["expected_date"], r["balance"]] for r in phases],
               total_row=["Total", "", "", "", _sum(phases, "balance")])
    return Report("receivables", "Receivables", "Money clients still owe, by how late it is.", [t1, t2, t3])


def engagements(s: date, e: date) -> Report:
    rows = _q("""
        SELECT e.code, e.type, e.title, c.name AS client, e.status, f.contract_value, f.invoiced, f.cash_received,
               greatest(f.pending, 0) AS pending, f.expenses, f.cash_contribution
        FROM engagements e JOIN v_engagement_financials f ON f.engagement_id = e.id LEFT JOIN clients c ON c.id = e.client_id
        WHERE e.deleted_at IS NULL AND (e.start_date IS NULL OR e.start_date <= :e) AND (e.end_date IS NULL OR e.end_date >= :s)
        ORDER BY f.cash_contribution DESC""", s=s, e=e)
    t = Table("Profitability by project / workshop / program", ["Code", "Type", "Title", "Client", "Status", "Contract",
              "Invoiced", "Received", "Pending", "Expenses", "Contribution", "Margin %"], money={5, 6, 7, 8, 9, 10})
    t.rows = [[r["code"], r["type"].title(), r["title"], r["client"], r["status"], r["contract_value"], r["invoiced"],
               r["cash_received"], r["pending"], r["expenses"], r["cash_contribution"],
               round(r["cash_contribution"] / r["cash_received"] * 100, 1) if r["cash_received"] else "—"] for r in rows]
    t.total_row = ["Total", "", "", "", "", _sum(rows, "contract_value"), _sum(rows, "invoiced"), _sum(rows, "cash_received"),
                   _sum(rows, "pending"), _sum(rows, "expenses"), _sum(rows, "cash_contribution"), ""]
    return Report("engagements", "Engagement profitability",
                  "Contribution = cash received − expenses booked against the engagement (salaries are not allocated).", [t])


def bank(s: date, e: date) -> Report:
    rows = _q("""
        SELECT b.name, b.opening_balance,
               coalesce(sum(t.amount) FILTER (WHERE t.direction='credit' AND t.txn_date < :s),0)
             - coalesce(sum(t.amount) FILTER (WHERE t.direction='debit' AND t.txn_date < :s),0) AS before,
               coalesce(sum(t.amount) FILTER (WHERE t.direction='credit' AND t.txn_date BETWEEN :s AND :e),0) AS credits,
               coalesce(sum(t.amount) FILTER (WHERE t.direction='debit' AND t.txn_date BETWEEN :s AND :e),0) AS debits,
               (SELECT max(statement_date) FROM bank_reconciliations r WHERE r.bank_account_id = b.id) AS reconciled
        FROM bank_accounts b LEFT JOIN transactions t ON t.bank_account_id = b.id GROUP BY b.id ORDER BY b.name""", s=s, e=e)
    t = Table("Bank & cash summary", ["Account", "Balance at start", "Credits", "Debits", "Balance at end", "Last reconciled"],
              money={1, 2, 3, 4})
    for r in rows:
        start = r["opening_balance"] + r["before"]
        t.rows.append([r["name"], start, r["credits"], r["debits"], start + r["credits"] - r["debits"], r["reconciled"]])
    if t.rows:
        t.total_row = ["Total", sum(x[1] for x in t.rows), sum(x[2] for x in t.rows), sum(x[3] for x in t.rows),
                       sum(x[4] for x in t.rows), ""]
    return Report("bank", "Bank summary", "Opening balance + credits − debits, per account.", [t])


def founders(s: date, e: date) -> Report:
    rows = _q("""
        SELECT u.full_name, u.role, coalesce(sum(x.amount),0) total,
               coalesce(sum(x.amount) FILTER (WHERE x.claim_status='unclaimed'),0) unclaimed,
               coalesce(sum(x.amount) FILTER (WHERE x.claim_status IN ('submitted','under_review')),0) review,
               coalesce(sum(x.amount) FILTER (WHERE x.claim_status IN ('approved','reimbursement_pending')),0) to_pay,
               coalesce(sum(x.amount) FILTER (WHERE x.claim_status='reimbursed'),0) reimbursed,
               coalesce(sum(x.amount) FILTER (WHERE x.claim_status='rejected'),0) rejected
        FROM expenses x JOIN users u ON u.id = x.paid_by_user_id
        WHERE x.status='active' AND x.expense_date BETWEEN :s AND :e GROUP BY u.full_name, u.role ORDER BY u.role, total DESC""",
              s=s, e=e)
    t = Table("Paid personally", ["Person", "Role", "Total", "Not claimed", "In review", "Approved · to pay", "Reimbursed",
                                  "Rejected"], money={2, 3, 4, 5, 6, 7})
    t.rows = [[r["full_name"], "Founder" if r["role"] == "admin" else "Employee", r["total"], r["unclaimed"], r["review"],
               r["to_pay"], r["reimbursed"], r["rejected"]] for r in rows]
    company = _q("""SELECT coalesce(sum(amount),0) a FROM expenses WHERE status='active' AND paid_source='company_account'
                    AND expense_date BETWEEN :s AND :e""", s=s, e=e)[0]["a"]
    t2 = Table("Company-paid expenses in the period", ["", "Amount"], money={1}, rows=[["Paid from company accounts", company]])
    return Report("founders", "Founder & staff expenses",
                  "Money spent from personal pockets, and how much of it is still owed back.", [t, t2])


def salary(s: date, e: date) -> Report:
    rows = _q("""
        SELECT to_char(p.period_start, 'Mon YYYY') AS month, p.period_start, e.full_name, e.employee_code, p.payslip_no,
               p.gross_earnings, p.total_deductions, p.net_pay, p.status
        FROM payslips p JOIN employees e ON e.id = p.employee_id
        WHERE p.status IN ('published','paid') AND p.period_start BETWEEN date_trunc('month', CAST(:s AS date)) AND :e
        ORDER BY p.period_start, e.full_name""", s=s, e=e)
    t = Table("Salaries", ["Month", "Employee", "ID", "Payslip", "Gross", "Deductions", "Net pay", "Status"], money={4, 5, 6})
    t.rows = [[r["month"], r["full_name"], r["employee_code"], r["payslip_no"], r["gross_earnings"], r["total_deductions"],
               r["net_pay"], r["status"]] for r in rows]
    t.total_row = ["Total", "", "", "", _sum(rows, "gross_earnings"), _sum(rows, "total_deductions"), _sum(rows, "net_pay"), ""]
    return Report("salary", "Salary report", "Published and paid payslips.", [t])


# ------------------------------------------------------------------ operational

def workshops(s: date, e: date) -> Report:
    colleges = _q("""
        SELECT c.name AS college, count(DISTINCT e.id) workshops, coalesce(sum(DISTINCT e.participant_count),0) AS students_raw,
               (SELECT coalesce(sum(w.student_count),0) FROM workshop_sections w JOIN engagements e2 ON e2.id = w.engagement_id
                  WHERE e2.client_id = c.id AND e2.type='workshop' AND w.deleted_at IS NULL AND e2.deleted_at IS NULL
                    AND (e2.start_date IS NULL OR e2.start_date BETWEEN :s AND :e)) AS students,
               coalesce(sum(f.contract_value),0) value, coalesce(sum(f.cash_received),0) received
        FROM engagements e JOIN clients c ON c.id = e.client_id JOIN v_engagement_financials f ON f.engagement_id = e.id
        WHERE e.type='workshop' AND e.deleted_at IS NULL AND (e.start_date IS NULL OR e.start_date BETWEEN :s AND :e)
        GROUP BY c.id, c.name ORDER BY workshops DESC""", s=s, e=e)
    t1 = Table("College-wise workshops", ["College", "Workshops", "Students trained", "Value", "Received"], money={3, 4},
               rows=[[r["college"], r["workshops"], r["students"] or r["students_raw"], r["value"], r["received"]] for r in colleges])
    branches = _q("""
        SELECT coalesce(w.branch, w.title) AS branch, count(*) sections, sum(w.student_count) students
        FROM workshop_sections w JOIN engagements e ON e.id = w.engagement_id
        WHERE w.deleted_at IS NULL AND e.deleted_at IS NULL AND (e.start_date IS NULL OR e.start_date BETWEEN :s AND :e)
        GROUP BY 1 ORDER BY 3 DESC""", s=s, e=e)
    t2 = Table("Branch-wise participation", ["Branch / topic", "Sections", "Students"],
               rows=[[r["branch"], r["sections"], r["students"]] for r in branches])
    trainers = _q("""
        SELECT m.full_name, count(DISTINCT x.engagement_id) engagements, count(DISTINCT x.section_id) sections,
               coalesce(sum(s.student_count),0) students
        FROM engagement_members x JOIN employees m ON m.id = x.employee_id
        JOIN engagements e ON e.id = x.engagement_id LEFT JOIN workshop_sections s ON s.id = x.section_id
        WHERE x.removed_at IS NULL AND x.role = 'trainer' AND (e.start_date IS NULL OR e.start_date BETWEEN :s AND :e)
        GROUP BY m.full_name ORDER BY engagements DESC""", s=s, e=e)
    t3 = Table("Trainer workload", ["Trainer", "Engagements", "Sections", "Students"],
               rows=[[r["full_name"], r["engagements"], r["sections"], r["students"]] for r in trainers])
    return Report("workshops", "Workshops & training delivery", "Colleges reached, branches covered and trainer workload.",
                  [t1, t2, t3])


def operations(s: date, e: date) -> Report:
    status = _q("""SELECT type, status, count(*) n FROM engagements WHERE deleted_at IS NULL GROUP BY 1, 2 ORDER BY 1, 2""")
    t1 = Table("Projects, workshops, programs & events by status", ["Type", "Status", "Count"],
               rows=[[r["type"].title(), r["status"], r["n"]] for r in status])
    delayed = _q("""SELECT code, title, end_date, progress_pct FROM engagements WHERE deleted_at IS NULL
                    AND status IN ('active','upcoming') AND end_date < current_date ORDER BY end_date""")
    t2 = Table("Running late (past end date, not completed)", ["Code", "Title", "End date", "Progress %"],
               rows=[[r["code"], r["title"], r["end_date"], r["progress_pct"]] for r in delayed])
    tasks = _q("""
        SELECT m.full_name, count(*) total, count(*) FILTER (WHERE t.status='completed') done,
               count(*) FILTER (WHERE t.status <> 'completed' AND t.due_date < current_date) overdue
        FROM task_assignees a JOIN tasks t ON t.id = a.task_id AND t.deleted_at IS NULL JOIN employees m ON m.id = a.employee_id
        WHERE t.created_at::date <= :e GROUP BY m.full_name ORDER BY total DESC""", e=e)
    t3 = Table("Task completion", ["Person", "Tasks", "Completed", "Overdue", "Completion %"],
               rows=[[r["full_name"], r["total"], r["done"], r["overdue"],
                      round(r["done"] * 100 / r["total"], 0) if r["total"] else 0] for r in tasks])
    att = _q("""
        SELECT m.full_name, count(*) FILTER (WHERE a.status IN ('present','wfh','on_duty')) present,
               count(*) FILTER (WHERE a.status='half_day') half, count(*) FILTER (WHERE a.status='leave') leave,
               count(*) FILTER (WHERE a.status='absent') absent
        FROM attendance a JOIN employees m ON m.id = a.employee_id WHERE a.work_date BETWEEN :s AND :e
        GROUP BY m.full_name ORDER BY m.full_name""", s=s, e=e)
    t4 = Table("Attendance", ["Person", "Present / WFH / on duty", "Half days", "Leave", "Absent"],
               rows=[[r["full_name"], r["present"], r["half"], r["leave"], r["absent"]] for r in att])
    return Report("operations", "Operations & people", "Delivery status, delays, tasks and attendance.",
                  [t1, t2, t3, t4])



# ------------------------------------------------------------------ by category / one engagement

TYPE_LABELS = {"project": "Projects", "workshop": "Workshops", "program": "Programs", "event": "Events"}


def portfolio(s: date, e: date, type: str | None = None, **_) -> Report:
    """Money & profit for every project / workshop / program / event (or one category) in the period."""
    from app.models import Engagement
    from app.services import centres
    from sqlalchemy import select
    q = select(Engagement).where(Engagement.deleted_at.is_(None),
                                 (Engagement.start_date.is_(None)) | (Engagement.start_date <= e),
                                 (Engagement.end_date.is_(None)) | (Engagement.end_date >= s))
    if type in TYPE_LABELS:
        q = q.where(Engagement.type == type)
    engs = db.session.scalars(q.order_by(Engagement.type, Engagement.start_date.desc().nullslast())).all()
    clients = {r["id"]: r["name"] for r in _q("SELECT id, name FROM clients")} if engs else {}
    cols = ["Code", "Type", "Title", "Client", "Status", "Start", "End", "Budget", "Received", "Pending",
            "Paid costs", "Salaries", "Trainer pay", "Still to pay", "Expected profit", "Actual profit", "Margin %"]
    t = Table(f"{TYPE_LABELS.get(type, 'All engagements')} — money & profit", cols, money={7, 8, 9, 10, 11, 12, 13, 14, 15})
    tot = {k: Decimal("0") for k in ("budget", "received", "pending", "paid", "salary", "trainer", "still_to_pay",
                                    "expected_profit", "actual_profit")}
    for g in engs:
        m = centres.summary(g)["total"]
        for k in tot:
            tot[k] += m[k]
        t.rows.append([g.code, g.type.title(), g.title, clients.get(g.client_id, "—"), g.status.replace("_", " "),
                       g.start_date, g.end_date, m["budget"], m["received"], m["pending"], m["paid"], m["salary"],
                       m["trainer"], m["still_to_pay"], m["expected_profit"], m["actual_profit"],
                       round(m["expected_profit"] / m["budget"] * 100, 1) if m["budget"] else "—"])
    t.total_row = ["Total", "", f"{len(engs)} records", "", "", "", "", tot["budget"], tot["received"], tot["pending"],
                   tot["paid"], tot["salary"], tot["trainer"], tot["still_to_pay"], tot["expected_profit"],
                   tot["actual_profit"], round(tot["expected_profit"] / tot["budget"] * 100, 1) if tot["budget"] else "—"]
    by_type = {}
    for r in t.rows:
        d = by_type.setdefault(r[1], [0, Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")])
        d[0] += 1; d[1] += r[7]; d[2] += r[8]; d[3] += r[10]; d[4] += r[14]
    t2 = Table("Summary by category", ["Category", "Count", "Budget", "Received", "Paid costs", "Expected profit"],
               money={2, 3, 4, 5}, rows=[[k, *v] for k, v in by_type.items()])
    return Report("portfolio", f"{TYPE_LABELS.get(type, 'Projects, workshops, programs & events')} — money & profit",
                  "Budget, money received, costs (expenses, trainer payments, salaries for the days worked) and profit "
                  "for each record active in the period.", [t2, t] if not type else [t])


def engagement_report(s: date, e: date, engagement=None, **_) -> Report:
    """Everything about one project / workshop / program / event (dates of the record, not the period)."""
    from app.models import Engagement
    from app.services import centres
    g = db.session.get(Engagement, engagement) if engagement else None
    if g is None:
        return Report("engagement", "Choose a project / workshop", "Pick one record to download its full report.", [])
    m = centres.summary(g)
    tot = m["total"]
    client = _q("SELECT name FROM clients WHERE id = :c", c=g.client_id)
    t0 = Table("Summary", ["Item", "Value"], rows=[
        ["Code", g.code], ["Title", g.title], ["Type", g.type.title()], ["Client", client[0]["name"] if client else "—"],
        ["Status", g.status.replace("_", " ")], ["Dates", f"{g.start_date:%d-%m-%Y} to {g.end_date:%d-%m-%Y}" if g.start_date and g.end_date else "—"],
        ["Participants", g.participant_count or "—"], ["Budget / contract", tot["budget"]], ["Money received", tot["received"]],
        ["Pending from client", tot["pending"]], ["Paid so far (all costs)", tot["paid"]], ["  of which salaries", tot["salary"]],
        ["  of which trainer payments", tot["trainer"]], ["Still to pay (salaries + fees)", tot["still_to_pay"]],
        ["Expected profit", tot["expected_profit"]], ["Actual profit (received − paid)", tot["actual_profit"]]])
    t0.money = {1}
    unit = "Centre" if g.type == "program" else "Section"
    t1 = Table(f"{unit}-wise", [unit, "Trainers", "Budget", "Received", "Pending", "Trainer exp.", "Salaries", "Fynity exp.",
                                 "Other exp.", "Paid total", "Still to pay", "Expected profit", "Actual profit"],
               money={2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12},
               rows=[[r["title"], ", ".join(r.get("trainers") or []) or "—", r["budget"], r["received"], r["pending"],
                      r["trainer"], r["salary"], r["fynity"], r["other"], r["paid"], r["still_to_pay"],
                      r["expected_profit"], r["actual_profit"]] for r in m["rows"]])
    t2 = Table("Trainers & pay", ["Trainer", unit, "Planned salary", "Salary paid", "Agreed fee", "Paid to them",
                                  "Claims", "Actual cost"], money={2, 3, 4, 5, 6, 7},
               rows=[[p["name"], p["centre"], p["planned"] or Decimal("0"), p["salary"], p["fee"], p["paid_to"],
                      p["paid_by"], p["actual"]] for p in m["tracker"]])
    phases = _q("""SELECT seq, name, expected_date, expected_amount, amount_received, balance, payment_status
                   FROM v_payment_phase_status WHERE engagement_id = :g ORDER BY seq""", g=g.id)
    t3 = Table("Payment phases", ["#", "Phase", "Due", "Expected", "Received", "Balance", "Status"], money={3, 4, 5},
               rows=[[r["seq"], r["name"], r["expected_date"], r["expected_amount"], r["amount_received"], r["balance"],
                      r["payment_status"]] for r in phases])
    receipts = _q("""SELECT receipt_no, received_date, amount, payment_method, reference_no, status FROM receipts
                     WHERE engagement_id = :g ORDER BY received_date""", g=g.id)
    t4 = Table("Payments received", ["Receipt", "Date", "Amount", "Method", "Reference", "Status"], money={2},
               rows=[[r["receipt_no"], r["received_date"], r["amount"], r["payment_method"], r["reference_no"], r["status"]]
                     for r in receipts])
    invoices = _q("""SELECT i.invoice_no, i.invoice_date, i.due_date, i.total_amount, b.amount_received, b.balance_due, i.status
                     FROM invoices i JOIN v_invoice_balance b ON b.id = i.id WHERE i.engagement_id = :g
                     ORDER BY i.invoice_date""", g=g.id)
    t5 = Table("Invoices", ["Invoice", "Date", "Due", "Total", "Received", "Balance", "Status"], money={3, 4, 5},
               rows=[[r["invoice_no"] or "Draft", r["invoice_date"], r["due_date"], r["total_amount"], r["amount_received"],
                      r["balance_due"], r["status"]] for r in invoices])
    exps = _q("""SELECT x.expense_no, x.expense_date, x.description, c.name AS category, s.title AS section,
                        p.full_name AS payee, x.paid_source, x.amount
                 FROM expenses x JOIN finance_categories c ON c.id = x.category_id
                 LEFT JOIN workshop_sections s ON s.id = x.section_id LEFT JOIN employees p ON p.id = x.payee_employee_id
                 WHERE x.engagement_id = :g AND x.status = 'active' ORDER BY x.expense_date""", g=g.id)
    t6 = Table("Expenses", ["No.", "Date", "What", "Category", unit, "For", "Paid from", "Amount"], money={7},
               rows=[[r["expense_no"], r["expense_date"], r["description"], r["category"], r["section"] or "—",
                      r["payee"] or "—", "Company" if r["paid_source"] == "company_account" else "Personal", r["amount"]]
                     for r in exps])
    t6.total_row = ["Total", "", "", "", "", "", "", _sum(exps, "amount")]
    tables = [t0, t1, t2, t3, t4, t5, t6] if m["has_centres"] else [t0, t2, t3, t4, t5, t6]
    return Report("engagement", f"{g.code} · {g.title}", f"Full {g.type} report — money, {unit.lower()}s, trainers, "
                  "payments, invoices and expenses.", tables)


REPORTS = {
    "monthly": (monthly, "Monthly income & expenses", "Financial"),
    "pnl": (pnl, "Profit & loss", "Financial"),
    "receivables": (receivables, "Receivables & ageing", "Financial"),
    "engagements": (engagements, "Engagement profitability", "Financial"),
    "bank": (bank, "Bank summary", "Financial"),
    "founders": (founders, "Founder & staff expenses", "Financial"),
    "salary": (salary, "Salary report", "Financial"),
    "workshops": (workshops, "Workshops & trainers", "Operational"),
    "operations": (operations, "Operations & people", "Operational"),
    "portfolio": (portfolio, "Projects, workshops, programs & events — money & profit", "By category"),
    "engagement": (engagement_report, "One project / workshop / program / event — full report", "By category"),
}
OPTION_REPORTS = {"portfolio", "engagement"}


def run(key: str, s: date, e: date, **opts) -> Report:
    fn = REPORTS[key][0]
    return fn(s, e, **opts) if key in OPTION_REPORTS else fn(s, e)


def to_pdf(rep: Report, period_label: str) -> bytes:
    """Branded A4 landscape PDF of any report."""
    from flask import render_template
    from weasyprint import HTML

    from app.services.invoice_pdf import company_context
    from app.utils.dates import now_ist
    html = render_template("pdf/report.html", rep=rep, period_label=period_label, company=company_context(),
                           generated=now_ist())
    return HTML(string=html).write_pdf()


def to_csv(rep: Report) -> str:
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    for t in rep.tables:
        w.writerow([t.title])
        w.writerow(t.columns)
        for r in t.rows + ([t.total_row] if t.total_row else []):
            w.writerow([_plain(v) for v in r])
        w.writerow([])
    return "﻿" + buf.getvalue()           # BOM so Excel opens ₹ / Indian text correctly


def to_xlsx(rep: Report, period_label: str) -> bytes:
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    wb.remove(wb.active)
    head = PatternFill("solid", fgColor="1D1D3F")
    for i, t in enumerate(rep.tables, 1):
        ws = wb.create_sheet(title=(f"{i} {t.title}")[:31].replace("/", "-").replace("&", "and"))
        ws.append([rep.title, period_label])
        ws["A1"].font = Font(bold=True, size=13)
        ws.append([])
        ws.append(t.columns)
        for c in ws[3]:
            c.font, c.fill = Font(bold=True, color="FFFFFF"), head
        for r in t.rows + ([t.total_row] if t.total_row else []):
            ws.append([float(v) if isinstance(v, Decimal) else v for v in r])
        if t.total_row:
            for c in ws[ws.max_row]:
                c.font = Font(bold=True)
        for col in t.money:
            for row in ws.iter_rows(min_row=4, min_col=col + 1, max_col=col + 1):
                for c in row:
                    c.number_format = '₹#,##,##0.00'
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = min(48, max(12, max(len(str(c.value or "")) for c in col) + 2))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _plain(v):
    if isinstance(v, date):
        return v.strftime("%d-%m-%Y")
    return "" if v is None else v
