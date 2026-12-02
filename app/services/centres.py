"""Centre-wise money for programs (and section-wise for workshops).

A program can run at one centre or several (e.g. Aarohan AI fellowship: YTC Chintapalli, then YTC Pedhabayalu and
Araku Valley two months later). For each centre:

  * allocated budget  = the centre's budget
  * received          = receipts allocated to payment phases / invoices marked for that centre
  * pending           = budget − received
  * paid expenses     = expenses tagged with the centre, split by type:
        trainer expenses  – paid to a trainer / staff member, or paid by them personally (travel, stay …)
        salaries          – paid payslips of the people on that centre's team, for the months they were there
        Fynity expenses   – "other business" categories (office, software, general Fynity …)
        other expenses    – project-related categories (program expenses …)
  * still to pay      = salary still due (planned − paid) + trainer fees still due (agreed fee − paid to them)
  * expected profit   = budget − (paid expenses + still to pay)
  * actual profit     = money received − paid expenses (final once the client has paid and everyone is paid)
  * utilisation       = paid expenses ÷ budget

Expenses / receipts / people not tied to a centre are shown on a separate "Whole program (not linked to a centre)" line, so
the centre lines plus that line always add up to the program totals.
"""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import text

from app.extensions import db
from app.utils.dates import months_between

ZERO = Decimal("0")
BUCKETS = [("trainer", "Trainer expenses"), ("salary", "Salaries"), ("fynity", "Fynity expenses"),
           ("other", "Other expenses")]
PENDING_CLAIMS = ("unclaimed", "submitted", "under_review", "approved", "reimbursement_pending")
UNASSIGNED = None


def _bucket(row) -> str:
    if row["payee_employee_id"] or row["cat_code"] == "trainer_payment" or row["paid_source"] == "employee_personal":
        return "trainer"
    if row["cat_code"] == "salary":
        return "salary"
    if row["group_code"] == "exp_business":
        return "fynity"
    return "other"


def _overlap(a1: date | None, a2: date | None, b1: date, b2: date) -> bool:
    return (a1 is None or a1 <= b2) and (a2 is None or a2 >= b1)


def _overlap_days(a1: date | None, a2: date | None, b1: date, b2: date) -> int:
    lo, hi = max(a1 or b1, b1), min(a2 or b2, b2)
    return max((hi - lo).days + 1, 0)


def _planned(monthly: Decimal, start: date | None, end: date | None) -> Decimal | None:
    if not monthly or not start or not end or end < start:
        return None
    m, d = months_between(start, end)
    return (monthly * m + monthly * Decimal(d) / Decimal(30)).quantize(Decimal("1"), ROUND_HALF_UP)


def _monthly_salary(emp_id, on: date) -> Decimal:
    from app.services.payroll import current_structure
    from app.services.selfservice import _is_earning
    s = current_structure(emp_id, on)
    if s is None:
        return ZERO
    return sum((l.monthly_amount for l in s.lines if _is_earning(l.component_code)), ZERO)


def summary(eng) -> dict:
    """Everything the Centres tab shows."""
    p = {"e": eng.id}
    centres = db.session.execute(text("""
        SELECT id, title, location, start_date, end_date, status, budget, student_count
        FROM workshop_sections WHERE engagement_id = :e AND deleted_at IS NULL
        ORDER BY sort_order, created_at"""), p).mappings().all()
    keys = [c["id"] for c in centres] + [UNASSIGNED]
    blank = lambda: {"budget": ZERO, "received": ZERO, "trainer": ZERO, "salary": ZERO, "fynity": ZERO,  # noqa: E731
                     "other": ZERO, "pending_claims": ZERO, "planned_salary": ZERO, "fees_agreed": ZERO,
                     "fees_due": ZERO}
    acc = {k: blank() for k in keys}
    for c in centres:
        acc[c["id"]]["budget"] = c["budget"] or ZERO

    # ---- received (allocations follow the phase's or invoice's centre)
    total_received = db.session.scalar(text(
        "SELECT coalesce(sum(amount), 0) FROM receipts WHERE engagement_id = :e AND status = 'active'"), p) or ZERO
    for sid, amt in db.session.execute(text("""
            SELECT coalesce(ph.section_id, i.section_id) AS sid, sum(ra.amount)
            FROM receipt_allocations ra JOIN receipts r ON r.id = ra.receipt_id AND r.status = 'active'
            LEFT JOIN payment_phases ph ON ph.id = ra.payment_phase_id
            LEFT JOIN invoices i ON i.id = ra.invoice_id
            WHERE r.engagement_id = :e AND coalesce(ph.section_id, i.section_id) IS NOT NULL
            GROUP BY 1"""), p):
        if sid in acc:
            acc[sid]["received"] += amt
    acc[UNASSIGNED]["received"] = total_received - sum(acc[k]["received"] for k in keys if k is not UNASSIGNED)

    # ---- expenses
    people: dict[tuple, dict] = {}         # (employee_id, centre) -> cost line

    def person(emp_id, sid):
        key = (emp_id, sid if sid in acc else UNASSIGNED)
        if key not in people:
            people[key] = {"employee_id": emp_id, "centre_id": key[1], "salary": ZERO, "paid_to": ZERO,
                           "paid_by": ZERO, "planned": None, "fee": ZERO, "role": None}
        return people[key]

    user_emp = dict(db.session.execute(text(
        "SELECT user_id, id FROM employees WHERE user_id IS NOT NULL AND deleted_at IS NULL")).all())
    expenses = db.session.execute(text("""
        SELECT x.section_id, x.amount, x.payee_employee_id, x.paid_by_user_id, x.paid_source, x.claim_status,
               c.code AS cat_code, pc.code AS group_code
        FROM expenses x JOIN finance_categories c ON c.id = x.category_id
        LEFT JOIN finance_categories pc ON pc.id = c.parent_id
        WHERE x.engagement_id = :e AND x.status = 'active' AND x.claim_status <> 'rejected'"""), p).mappings().all()
    for x in expenses:
        sid = x["section_id"] if x["section_id"] in acc else UNASSIGNED
        acc[sid][_bucket(x)] += x["amount"]
        if x["claim_status"] in PENDING_CLAIMS:
            acc[sid]["pending_claims"] += x["amount"]
        if x["payee_employee_id"]:
            person(x["payee_employee_id"], sid)["paid_to"] += x["amount"]
        elif x["paid_source"] == "employee_personal" and user_emp.get(x["paid_by_user_id"]):
            person(user_emp[x["paid_by_user_id"]], sid)["paid_by"] += x["amount"]

    # ---- salaries: paid payslips of team members, for the months they were on this program
    members = db.session.execute(text("""
        SELECT m.employee_id, m.section_id, m.assigned_from, m.assigned_to, m.role, m.agreed_fee,
               coalesce(m.assigned_from, s.start_date, e.start_date) AS d1,
               coalesce(m.assigned_to, s.end_date, e.end_date) AS d2
        FROM engagement_members m JOIN engagements e ON e.id = m.engagement_id
        LEFT JOIN workshop_sections s ON s.id = m.section_id
        WHERE m.engagement_id = :e AND m.removed_at IS NULL"""), p).mappings().all()
    if members:
        emp_ids = list({m["employee_id"] for m in members})
        # all of these people's memberships anywhere, to share a month's salary when they were in two places at once
        everywhere = db.session.execute(text("""
            SELECT m.employee_id, coalesce(m.assigned_from, s.start_date, e.start_date) AS d1,
                   coalesce(m.assigned_to, s.end_date, e.end_date) AS d2
            FROM engagement_members m JOIN engagements e ON e.id = m.engagement_id AND e.deleted_at IS NULL
            LEFT JOIN workshop_sections s ON s.id = m.section_id
            WHERE m.removed_at IS NULL AND m.employee_id = ANY(:ids)"""), {"ids": emp_ids}).mappings().all()
        slips = db.session.execute(text("""
            SELECT employee_id, period_start, period_end, gross_earnings FROM payslips
            WHERE status = 'paid' AND employee_id = ANY(:ids)"""), {"ids": emp_ids}).mappings().all()
        for m in members:
            line = person(m["employee_id"], m["section_id"])
            line["role"] = line["role"] or m["role"]
            line["fee"] += m["agreed_fee"] or ZERO
            for s in slips:
                if s["employee_id"] != m["employee_id"] or not _overlap(m["d1"], m["d2"], s["period_start"], s["period_end"]):
                    continue
                # the part of the month they were here, shared if they had other assignments in the same days
                days = _overlap_days(m["d1"], m["d2"], s["period_start"], s["period_end"])
                month_days = (s["period_end"] - s["period_start"]).days + 1
                n = sum(1 for o in everywhere if o["employee_id"] == m["employee_id"]
                        and _overlap(o["d1"], o["d2"], s["period_start"], s["period_end"])) or 1
                share = (s["gross_earnings"] * days / month_days / n).quantize(Decimal("0.01"))
                line["salary"] += share
                acc[line["centre_id"]]["salary"] += share
            if m["d1"] and m["d2"]:
                planned = _planned(_monthly_salary(m["employee_id"], m["d1"]), m["d1"], m["d2"])
                if planned:
                    line["planned"] = (line["planned"] or ZERO) + planned
                    acc[line["centre_id"]]["planned_salary"] += planned

    # ---- trainer fees still due
    for line in people.values():
        if line["fee"]:
            acc[line["centre_id"]]["fees_agreed"] += line["fee"]
            acc[line["centre_id"]]["fees_due"] += max(line["fee"] - line["paid_to"], ZERO)

    # ---- assemble
    def finish(row: dict) -> dict:
        row["paid"] = sum(row[b] for b, _ in BUCKETS)
        row["pending"] = max(row["budget"] - row["received"], ZERO)
        row["profit"] = row["budget"] - row["paid"]
        row["utilization"] = (row["paid"] / row["budget"] * 100).quantize(Decimal("0.1")) if row["budget"] else None
        row["pending_salary"] = max(row["planned_salary"] - row["salary"], ZERO)
        row["still_to_pay"] = row["pending_salary"] + row["fees_due"]
        row["expected_cost"] = row["paid"] + row["still_to_pay"]
        row["expected_profit"] = row["budget"] - row["expected_cost"]
        row["actual_profit"] = row["received"] - row["paid"]
        row["recv_status"] = ("received" if row["budget"] and row["received"] >= row["budget"] else
                              "partial" if row["received"] > 0 else "pending")
        row["settled"] = row["pending"] == 0 and row["still_to_pay"] == 0 and row["pending_claims"] == 0
        return row

    rows = []
    for c in centres:
        rows.append(finish({**dict(c), **acc[c["id"]], "unassigned": False}))
    un = acc[UNASSIGNED]
    # contract value not split into centres / sections yet: counted in the total budget and shown as a notice,
    # not as an extra "section" row
    unallocated = (max(eng.contract_value - sum(acc[c["id"]]["budget"] for c in centres), ZERO)
                   if centres and eng.contract_value else ZERO)
    has_unassigned = any(un[k] for k in ("received", "trainer", "salary", "fynity", "other", "planned_salary",
                                         "fees_agreed"))
    if has_unassigned or not centres:
        rows.append(finish({"id": None, "title": (f"Whole {eng.type} (not linked to a centre)" if eng.type == "program" else
                                                  f"Whole {eng.type} (not linked to a section)") if centres else eng.title, "location": None,
                            "start_date": eng.start_date, "end_date": eng.end_date, "status": eng.status,
                            "student_count": None, **un, "unassigned": True}))
        if not centres:
            rows[-1]["budget"] = eng.contract_value or ZERO
            finish(rows[-1])
    sums = {k: sum((r[k] for r in rows), ZERO) for k in
            ("budget", "received", "trainer", "salary", "fynity", "other", "pending_claims", "planned_salary",
             "fees_agreed", "fees_due")}
    sums["budget"] += unallocated
    total = finish(sums)
    by_type = [(label, total[b], (total[b] / total["paid"] * 100).quantize(Decimal("0.1")) if total["paid"] else ZERO)
               for b, label in BUCKETS]

    names = dict(db.session.execute(text("SELECT id, full_name FROM employees")).all())
    centre_names = {c["id"]: c["title"] for c in centres}
    tracker = []
    for line in people.values():
        if not (line["salary"] or line["paid_to"] or line["paid_by"] or line["planned"] or line["fee"]
                or line["role"] == "trainer"):
            continue
        actual = line["salary"] + line["paid_to"] + line["paid_by"]
        tracker.append({**line, "name": names.get(line["employee_id"], "—"),
                        "fee_due": max(line["fee"] - line["paid_to"], ZERO),
                        "centre": centre_names.get(line["centre_id"], f"Whole {eng.type}"), "actual": actual,
                        "variance": (line["planned"] - line["salary"]) if line["planned"] is not None else None})
    order = {cid: i for i, cid in enumerate(centre_names)}
    tracker.sort(key=lambda t: (order.get(t["centre_id"], 99), t["name"]))
    for r in rows:
        r["trainers"] = [t["name"] for t in tracker if t["centre_id"] == r["id"]]
    return {"rows": rows, "total": total, "by_type": by_type, "tracker": tracker, "has_centres": bool(centres),
            "unallocated": unallocated, "sections_budget": sum((acc[c["id"]]["budget"] for c in centres), ZERO)}

