"""Finance → Payroll: salary structures, monthly runs, payslips (draft → published → paid). Admin-only."""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal, InvalidOperation

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select, text

from app.blueprints.auth.forms import EmptyForm
from app.blueprints.engagements.forms import bank_choices, option_choices
from app.extensions import db
from app.models import Employee, File, PayrollRun, Payslip, PayslipLine, SalaryStructure, SalaryStructureLine
from app.security.decorators import require_admin
from app.services import payroll as svc
from app.services.storage import read_bytes
from app.utils.dates import today_ist

bp = Blueprint("payroll", __name__, url_prefix="/payroll")
bp.before_request(require_admin)


def _amounts(prefix: str) -> dict:
    out = {}
    for c in svc.components(active_only=False):
        raw = (request.form.get(f"{prefix}{c.code}") or "").replace(",", "").strip()
        if raw:
            try:
                out[c.code] = Decimal(raw)
            except InvalidOperation:
                raise svc.PayrollError(f"{c.name}: enter a number.")
    return out


@bp.get("/")
def index():
    runs = db.session.execute(text("""
        SELECT r.id, r.period_month, count(p.id) FILTER (WHERE p.status <> 'void') n,
               count(p.id) FILTER (WHERE p.status = 'draft') drafts,
               count(p.id) FILTER (WHERE p.status = 'published') unpaid,
               coalesce(sum(p.net_pay) FILTER (WHERE p.status IN ('published','paid')),0) net,
               coalesce(sum(p.net_pay) FILTER (WHERE p.status = 'paid'),0) paid
        FROM payroll_runs r LEFT JOIN payslips p ON p.payroll_run_id = r.id
        GROUP BY r.id ORDER BY r.period_month DESC""")).mappings().all()
    staff = db.session.execute(text("""
        SELECT e.id, e.full_name, e.employee_code, e.designation, s.effective_from,
               (SELECT coalesce(sum(l.monthly_amount),0) FROM salary_structure_lines l JOIN salary_components c
                  ON c.code = l.component_code WHERE l.structure_id = s.id AND c.kind = 'earning') gross
        FROM employees e LEFT JOIN LATERAL (
            SELECT * FROM salary_structures ss WHERE ss.employee_id = e.id ORDER BY ss.effective_from DESC LIMIT 1) s ON true
        WHERE e.status = 'active' AND e.deleted_at IS NULL ORDER BY e.full_name""")).mappings().all()
    this_month = today_ist().replace(day=1)
    return render_template("payroll/index.html", runs=runs, staff=staff, this_month=this_month, empty=EmptyForm())


@bp.post("/generate")
def generate():
    if not EmptyForm().validate_on_submit():
        abort(400)
    try:
        month = date.fromisoformat((request.form.get("month") or "") + "-01")
    except ValueError:
        flash("Choose a month.", "error")
        return redirect(url_for("payroll.index"))
    run, n = svc.generate_month(month, current_user)
    db.session.commit()
    flash(f"{n} draft payslip{'s' if n != 1 else ''} created for {month:%B %Y}." if n else
          "No new payslips — everyone with a salary set already has one for that month.", "success" if n else "info")
    return redirect(url_for("payroll.run", run_id=run.id))


@bp.get("/runs/<uuid:run_id>")
def run(run_id: uuid.UUID):
    r = db.session.get(PayrollRun, run_id) or abort(404)
    rows = db.session.execute(text("""
        SELECT p.*, e.full_name, e.employee_code FROM payslips p JOIN employees e ON e.id = p.employee_id
        WHERE p.payroll_run_id = :r ORDER BY (p.status = 'void'), e.full_name"""), {"r": r.id}).mappings().all()
    return render_template("payroll/run.html", r=r, rows=rows)


@bp.route("/structures/<uuid:emp_id>", methods=["GET", "POST"])
def structure(emp_id: uuid.UUID):
    emp = db.session.get(Employee, emp_id) or abort(404)
    if request.method == "POST" and EmptyForm().validate_on_submit():
        try:
            eff = date.fromisoformat(request.form.get("effective_from") or "")
            svc.set_structure(emp, eff, _amounts("c-"), (request.form.get("reason") or "").strip() or None, current_user)
        except (svc.PayrollError, ValueError) as exc:
            db.session.rollback()
            flash(str(exc) if isinstance(exc, svc.PayrollError) else "Choose the date the salary applies from.", "error")
        else:
            db.session.commit()
            flash("Salary saved. Payslips already issued are not affected.", "success")
            return redirect(url_for("payroll.structure", emp_id=emp.id))
    history = db.session.scalars(select(SalaryStructure).where(SalaryStructure.employee_id == emp.id)
                                 .order_by(SalaryStructure.effective_from.desc())).all()
    lines = {s.id: {ln.component_code: ln.monthly_amount for ln in db.session.scalars(
        select(SalaryStructureLine).where(SalaryStructureLine.structure_id == s.id))} for s in history}
    current = lines.get(history[0].id, {}) if history else {}
    return render_template("payroll/structure.html", emp=emp, history=history, lines=lines, current=current,
                           comps=svc.components(), today=today_ist(), empty=EmptyForm())


@bp.route("/payslips/<uuid:ps_id>", methods=["GET", "POST"])
def payslip(ps_id: uuid.UUID):
    p = db.session.get(Payslip, ps_id) or abort(404)
    emp = db.session.get(Employee, p.employee_id)
    from app.models import EmployeeBankAccount
    pay_to = db.session.scalar(select(EmployeeBankAccount).where(EmployeeBankAccount.employee_id == emp.id,
                                                                 EmployeeBankAccount.is_primary.is_(True),
                                                                 EmployeeBankAccount.deleted_at.is_(None)))
    if request.method == "POST":
        if not EmptyForm().validate_on_submit():
            abort(400)
        action = request.form.get("action")
        try:
            if action == "save":
                svc.update_draft(p, _amounts("c-"), request.form.get("paid_days"), request.form.get("lop_days"),
                                 current_user)
                msg = "Draft saved."
            elif action == "publish":
                pd = request.form.get("payment_date")
                svc.publish(p, current_user, date.fromisoformat(pd) if pd else None)
                msg = f"Published as {p.payslip_no}. {emp.full_name} can now see it."
            elif action == "pay":
                svc.mark_paid(p, payment_date=date.fromisoformat(request.form["paid_on"]),
                              bank_account_id=uuid.UUID(request.form["bank_account_id"]),
                              payment_method=request.form.get("payment_method") or "Bank Transfer",
                              reference_no=request.form.get("reference_no"), actor=current_user)
                msg = "Marked paid. Salary debit posted to the ledger."
            elif action == "void":
                svc.void(p, request.form.get("reason") or "", current_user)
                msg = "Payslip voided."
            else:
                abort(400)
        except (svc.PayrollError, ValueError, KeyError) as exc:
            db.session.rollback()
            flash(str(exc) if isinstance(exc, ValueError) else "Fill in the payment details.", "error")
        else:
            db.session.commit()
            flash(msg, "success")
        return redirect(url_for("payroll.payslip", ps_id=p.id))
    lines = {ln.component_code: ln.amount for ln in db.session.scalars(
        select(PayslipLine).where(PayslipLine.payslip_id == p.id))}
    from app.services import outbox
    return render_template("payroll/payslip.html", pay_to=pay_to, p=p, emp=emp, lines=lines, mails=outbox.history(payslip_id=p.id),
                           comps=svc.components(active_only=False),
                           banks=bank_choices(), methods=option_choices("payment_method", "— Select —")[1:],
                           today=today_ist(), empty=EmptyForm())


@bp.get("/payslips/<uuid:ps_id>/pdf")
def payslip_pdf(ps_id: uuid.UUID):
    p = db.session.get(Payslip, ps_id) or abort(404)
    data = read_bytes(db.session.get(File, p.pdf_file_id)) if p.pdf_file_id else svc.render_pdf(p)
    resp = Response(data, mimetype="application/pdf")
    resp.headers["Content-Disposition"] = f'inline; filename="{p.payslip_no or "draft-payslip"}.pdf"'
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


# ------------------------------------------------------------------ all payslips: filters + full download

@bp.get("/payslips")
def payslips():
    """Every payslip, filtered by month / year / employee / status; downloadable with every component."""
    from app.security.crypto import decrypt
    from app.services import exports
    from app.utils.params import as_uuid
    a = request.args
    month = a.get("month") or ""                      # YYYY-MM
    try:
        year = int(a.get("year")) if a.get("year") else None
    except ValueError:
        year = None
    emp_id = as_uuid(a.get("employee"))
    status = a.get("status") if a.get("status") in ("draft", "published", "paid", "void") else None
    q = (a.get("q") or "").strip()
    where, params = ["true"], {}
    if len(month) == 7 and month[4] == "-" and month.replace("-", "").isdigit():
        where.append("to_char(p.period_start, 'YYYY-MM') = :m"); params["m"] = month
    elif year:
        where.append("extract(year FROM p.period_start) = :y"); params["y"] = year
    if emp_id:
        where.append("p.employee_id = :e"); params["e"] = emp_id
    if status:
        where.append("p.status = :s"); params["s"] = status
    if q:
        where.append("(e.full_name ILIKE :q OR e.employee_code ILIKE :q OR p.payslip_no ILIKE :q)")
        params["q"] = f"%{q}%"
    rows = db.session.execute(text(f"""
        SELECT p.*, e.full_name, e.employee_code, e.designation, e.department, e.email, e.joining_date,
               b.name AS bank_name_paid
        FROM payslips p JOIN employees e ON e.id = p.employee_id
        LEFT JOIN bank_accounts b ON b.id = p.bank_account_id
        WHERE {' AND '.join(where)} ORDER BY p.period_start DESC, e.full_name"""), params).mappings().all()

    if (fmt := exports.wanted()):
        ids = [r["id"] for r in rows]
        lines = db.session.execute(select(PayslipLine.payslip_id, PayslipLine.label, PayslipLine.kind,
                                          PayslipLine.amount).where(PayslipLine.payslip_id.in_(ids))
                                   .order_by(PayslipLine.seq)).all() if ids else []
        earn, ded, by = [], [], {}
        for pid, label, kind, amt in lines:
            group = earn if kind == "earning" else ded
            if label not in group:
                group.append(label)
            comp = by.setdefault(pid, {})
            comp[label] = comp.get(label, 0) + amt
        from app.models import EmployeeIdentity
        pans = {i.employee_id: (decrypt(i.pan_enc) if i.pan_enc else None)
                for i in db.session.scalars(select(EmployeeIdentity).where(
                    EmployeeIdentity.employee_id.in_({r["employee_id"] for r in rows})))} if rows else {}
        cols = [("Payslip no.", "text"), ("Month", "text"), ("Period from", "date"), ("Period to", "date"),
                ("Employee ID", "text"), ("Employee", "text"), ("PAN", "text"), ("Designation", "text"),
                ("Department", "text"), ("Email", "text"), ("Joining date", "date"), ("Working days", "number"),
                ("Paid days", "number"), ("LOP days", "number")]
        cols += [(f"{l} (earning)", "money") for l in earn] + [("Gross earnings", "money")]
        cols += [(f"{l} (deduction)", "money") for l in ded] + [("Total deductions", "money"), ("Net pay", "money"),
                 ("Net pay in words", "text"), ("Status", "text"), ("Published on", "datetime"),
                 ("Payment date", "date"), ("Paid from", "text"), ("Payment method", "text"), ("Reference", "text"),
                 ("Void reason", "text")]
        out = []
        for r in rows:
            comp = by.get(r["id"], {})
            out.append([r["payslip_no"] or "Draft", r["period_start"].strftime("%B %Y"), r["period_start"],
                        r["period_end"], r["employee_code"], r["full_name"], pans.get(r["employee_id"]),
                        r["designation"], r["department"], r["email"], r["joining_date"], r["working_days"],
                        r["paid_days"], r["lop_days"]]
                       + [comp.get(l) for l in earn] + [r["gross_earnings"]]
                       + [comp.get(l) for l in ded]
                       + [r["total_deductions"], r["net_pay"], r["net_pay_in_words"], r["status"].capitalize(),
                          r["published_at"], r["payment_date"], r["bank_name_paid"], r["payment_method"],
                          r["reference_no"], r["void_reason"]])
        return exports.respond("payslips", cols, out, fmt, actor=current_user, module="payroll")

    people = db.session.execute(select(Employee.id, Employee.full_name, Employee.employee_code)
                                .where(Employee.deleted_at.is_(None)).order_by(Employee.full_name)).all()
    years = [y for (y,) in db.session.execute(text(
        "SELECT DISTINCT extract(year FROM period_start)::int FROM payslips ORDER BY 1 DESC")).all()]
    live = [r for r in rows if r["status"] != "void"]
    totals = {"n": len(live), "gross": sum(r["gross_earnings"] for r in live),
              "deductions": sum(r["total_deductions"] for r in live), "net": sum(r["net_pay"] for r in live),
              "paid": sum(r["net_pay"] for r in live if r["status"] == "paid")}
    return render_template("payroll/payslips.html", rows=rows, people=people, years=years or [today_ist().year],
                           totals=totals, f={"month": month, "year": year, "employee": emp_id, "status": status, "q": q})
