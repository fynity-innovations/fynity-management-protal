"""People → Attendance & leave (admin): working-days register, approvals, per-person history, leave approvals."""
from __future__ import annotations

import calendar
import uuid
from datetime import date, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select, text

from app.blueprints.auth.forms import EmptyForm
from app.extensions import db
from app.models import Attendance, AttendanceCorrection, Employee, LeaveRequest
from app.security.decorators import require_admin
from app.services import work, workdays
from app.utils.dates import today_ist

bp = Blueprint("attendance", __name__, url_prefix="/attendance")
bp.before_request(require_admin)
CODES = {"present": "P", "absent": "A", "half_day": "½", "wfh": "W", "on_duty": "OD", "leave": "L"}
STATUSES = workdays.STATUSES
TYPE_LABELS = {"employee": "Employees", "trainer": "Trainers", "consultant": "Consultants", "intern": "Interns",
               "founder": "Founders"}


def _month() -> date:
    try:
        return date.fromisoformat((request.args.get("month") or today_ist().strftime("%Y-%m")) + "-01")
    except ValueError:
        return today_ist().replace(day=1)


def _engagement_options(emp_id=None):
    sql = """SELECT DISTINCT e.id, e.code, e.title FROM engagements e
             {join} WHERE e.deleted_at IS NULL ORDER BY e.code DESC"""
    if emp_id:
        rows = db.session.execute(text(sql.format(join="JOIN engagement_members m ON m.engagement_id = e.id "
                                                       "AND m.employee_id = :e AND m.removed_at IS NULL")),
                                  {"e": emp_id}).mappings().all()
    else:
        rows = db.session.execute(text(sql.format(join=""))).mappings().all()
    return [(str(r["id"]), f"{r['code']} · {r['title'][:50]}") for r in rows]


def _counts():
    return db.session.execute(text("""
        SELECT (SELECT count(*) FROM attendance WHERE approval_status = 'submitted') AS days,
               (SELECT count(*) FROM attendance_corrections WHERE status = 'pending') AS corrections,
               (SELECT count(*) FROM leave_requests WHERE status = 'pending') AS leave""")).mappings().one()


@bp.get("/")
def index():
    month = _month()
    days = calendar.monthrange(month.year, month.month)[1]
    last = month.replace(day=days)
    etype, q = request.args.get("type") or "", (request.args.get("q") or "").strip()
    stmt = select(Employee).where(Employee.status == "active", Employee.deleted_at.is_(None),
                                  Employee.archived_at.is_(None))
    if etype:
        stmt = stmt.where(Employee.employee_type == etype)
    if q:
        stmt = stmt.where(Employee.full_name.ilike(f"%{q}%") | Employee.employee_code.ilike(f"%{q}%"))
    emps = db.session.scalars(stmt.order_by(Employee.full_name)).all()
    grid: dict = {}
    for a in db.session.scalars(select(Attendance).where(Attendance.work_date >= month, Attendance.work_date <= last)):
        grid.setdefault(a.employee_id, {})[a.work_date.day] = a
    prev = (month - timedelta(days=1)).replace(day=1)
    nxt = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    return render_template("attendance/index.html", month=month, days=days, emps=emps, grid=grid, codes=CODES,
                           statuses=STATUSES, counts=_counts(), prev=prev, nxt=nxt, today=today_ist(),
                           empty=EmptyForm(), totals=workdays.team_totals(month, last), types=TYPE_LABELS,
                           f={"type": etype, "q": q}, engagements=_engagement_options(),
                           weekday=lambda d: date(month.year, month.month, d).weekday())


@bp.post("/mark")
def mark():
    """Admin adds or edits a working day directly (counts as approved; old values stay in the history)."""
    if not EmptyForm().validate_on_submit():
        abort(400)
    back = request.form.get("back") or ""
    try:
        emp_id = uuid.UUID(request.form["employee_id"])
        d = date.fromisoformat(request.form["work_date"])
        workdays.admin_set_day(emp_id, d, request.form["status"], request.form.get("work_summary"),
                               request.form.get("engagement_id"), request.form.get("note"), current_user)
    except (KeyError, ValueError) as exc:
        db.session.rollback()
        flash(str(exc) if isinstance(exc, workdays.WorkdayError) else "Choose a person, date and status.", "error")
        return redirect(url_for("attendance.index"))
    db.session.commit()
    flash("Working day saved. The previous values are kept in the history.", "success")
    if back == "person":
        return redirect(url_for("attendance.person", emp_id=emp_id, month=d.strftime("%Y-%m")))
    return redirect(url_for("attendance.index", month=d.strftime("%Y-%m")))


# ------------------------------------------------------------------ approvals

@bp.route("/approvals", methods=["GET", "POST"])
def approvals():
    if request.method == "POST":
        if not EmptyForm().validate_on_submit():
            abort(400)
        action = request.form.get("action")
        try:
            if action == "approve_selected":
                ids = [uuid.UUID(i) for i in request.form.getlist("ids")]
                if not ids:
                    raise workdays.WorkdayError("Tick the days you want to approve.")
                n = workdays.review_many(ids, current_user)
                msg = f"Approved {n} working day{'s' if n != 1 else ''}."
            elif action in ("approve", "reject"):
                row = db.session.get(Attendance, uuid.UUID(request.form["attendance_id"])) or abort(404)
                workdays.review(row, action == "approve", request.form.get("note"), current_user)
                msg = f"{row.work_date:%d-%m-%Y} {'approved' if action == 'approve' else 'rejected'}."
            elif action in ("approve_correction", "reject_correction"):
                corr = db.session.get(AttendanceCorrection, uuid.UUID(request.form["correction_id"])) or abort(404)
                workdays.decide_correction(corr, action == "approve_correction", request.form.get("note"),
                                           current_user)
                msg = f"Correction {corr.status}."
            else:
                abort(400)
        except (workdays.WorkdayError, ValueError, KeyError) as exc:
            db.session.rollback()
            flash(str(exc) if isinstance(exc, workdays.WorkdayError) else "Something was missing.", "error")
        else:
            db.session.commit()
            flash(msg, "success")
        return redirect(url_for("attendance.approvals", **({"emp": request.args["emp"]} if request.args.get("emp") else {})))
    emp_filter = request.args.get("emp") or ""
    params, extra = {}, ""
    if emp_filter:
        try:
            params["emp"] = uuid.UUID(emp_filter)
            extra = " AND a.employee_id = :emp"
        except ValueError:
            emp_filter = ""
    pending = db.session.execute(text(f"""
        SELECT a.*, e.full_name, e.employee_code, g.code AS eng_code, g.title AS eng_title
        FROM attendance a JOIN employees e ON e.id = a.employee_id LEFT JOIN engagements g ON g.id = a.engagement_id
        WHERE a.approval_status = 'submitted'{extra} ORDER BY a.work_date DESC, e.full_name LIMIT 500"""),
        params).mappings().all()
    corrections = db.session.execute(text("""
        SELECT c.*, e.full_name, e.employee_code, a.status AS current_status, a.work_summary AS current_summary,
               g.code AS eng_code
        FROM attendance_corrections c JOIN employees e ON e.id = c.employee_id
        LEFT JOIN attendance a ON a.employee_id = c.employee_id AND a.work_date = c.work_date
        LEFT JOIN engagements g ON g.id = c.requested_engagement_id
        WHERE c.status = 'pending' ORDER BY c.created_at""")).mappings().all()
    people = db.session.execute(text("""SELECT DISTINCT e.id, e.full_name FROM attendance a JOIN employees e
        ON e.id = a.employee_id WHERE a.approval_status = 'submitted' ORDER BY e.full_name""")).all()
    return render_template("attendance/approvals.html", pending=pending, corrections=corrections, empty=EmptyForm(),
                           labels=workdays.STATUS_LABELS, counts=_counts(), people=people, emp_filter=emp_filter)


# ------------------------------------------------------------------ one person

@bp.get("/people/<uuid:emp_id>")
def person(emp_id: uuid.UUID):
    emp = db.session.get(Employee, emp_id)
    if emp is None or emp.deleted_at is not None:
        abort(404)
    month = _month()
    last = month.replace(day=calendar.monthrange(month.year, month.month)[1])
    rows = db.session.execute(text("""
        SELECT a.*, g.code AS eng_code, g.title AS eng_title, u.full_name AS approver
        FROM attendance a LEFT JOIN engagements g ON g.id = a.engagement_id LEFT JOIN users u ON u.id = a.approved_by
        WHERE a.employee_id = :e AND a.work_date BETWEEN :s AND :t ORDER BY a.work_date DESC"""),
        {"e": emp.id, "s": month, "t": last}).mappings().all()
    prev = (month - timedelta(days=1)).replace(day=1)
    nxt = (last + timedelta(days=1))
    leaves = db.session.execute(text("""SELECT r.*, t.name AS type_name FROM leave_requests r
        JOIN leave_types t ON t.id = r.leave_type_id WHERE r.employee_id = :e ORDER BY r.start_date DESC LIMIT 20"""),
        {"e": emp.id}).mappings().all()
    return render_template("attendance/person.html", emp=emp, month=month, rows=rows, prev=prev, nxt=nxt,
                           month_sum=workdays.summary(emp.id, month, last),
                           all_sum=workdays.summary(emp.id, emp.joining_date, None),
                           history=workdays.history(emp.id), labels=workdays.STATUS_LABELS, statuses=STATUSES,
                           engagements=_engagement_options(emp.id), eng_names=workdays.engagement_names(),
                           leaves=leaves, today=today_ist(), empty=EmptyForm())


# ------------------------------------------------------------------ leave

@bp.route("/leave", methods=["GET", "POST"])
def leave():
    if request.method == "POST":
        if not EmptyForm().validate_on_submit():
            abort(400)
        try:
            req = db.session.get(LeaveRequest, uuid.UUID(request.form["request_id"]))
        except (KeyError, ValueError):
            abort(400)
        if req is None:
            abort(404)
        try:
            work.decide_leave(req, request.form.get("decision") == "approve", request.form.get("note"), current_user)
        except work.WorkError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(f"Leave {req.status}.", "success")
        return redirect(url_for("attendance.leave"))
    status = request.args.get("status") or "pending"
    if status not in ("pending", "approved", "rejected", "cancelled", "all"):
        status = "pending"
    rows = db.session.execute(text("""
        SELECT r.*, e.full_name, e.employee_code, t.name AS type_name FROM leave_requests r
        JOIN employees e ON e.id = r.employee_id JOIN leave_types t ON t.id = r.leave_type_id
        WHERE (:s = 'all' OR r.status = :s) ORDER BY r.start_date DESC LIMIT 200"""), {"s": status}).mappings().all()
    return render_template("attendance/leave.html", rows=rows, status=status, empty=EmptyForm())
