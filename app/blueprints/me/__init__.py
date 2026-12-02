"""Employee / trainer self-service. Every query is scoped to the signed-in person's own employee record."""
from __future__ import annotations

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select, text

from app.extensions import db
from app.models import Employee, EmployeeBankAccount, EmployeeIdentity, File, FileLink
from app.services import audit
from app.services.people import employee_for_user

bp = Blueprint("me", __name__, url_prefix="/me")


@bp.before_request
def employees_only():
    if current_user.role != "employee":
        abort(403)


def me_or_404() -> Employee:
    emp = employee_for_user(current_user)
    if emp is None:
        abort(404)
    return emp


def _assignments(emp_id):
    return db.session.execute(text("""
        SELECT m.role, e.type, e.code, e.title, e.status, e.start_date, e.end_date, e.location, e.delivery_mode,
               c.name AS client_name, s.title AS section_title, s.student_count
        FROM engagement_members m JOIN engagements e ON e.id = m.engagement_id
        LEFT JOIN clients c ON c.id = e.client_id LEFT JOIN workshop_sections s ON s.id = m.section_id
        WHERE m.employee_id = :e AND m.removed_at IS NULL AND e.deleted_at IS NULL
        ORDER BY (e.status IN ('completed','cancelled')), e.start_date NULLS LAST"""), {"e": emp_id}).mappings().all()


@bp.get("/")
def index():
    emp = employee_for_user(current_user)
    ctx = {"emp": emp, "assignments": _assignments(emp.id) if emp else []}
    if emp is not None:
        from app.services import selfservice, workdays
        from app.services.work import latest_announcements
        from app.utils.dates import today_ist
        ctx.update(selfservice.home_summary(emp))
        ctx["announcements"] = latest_announcements("employee")
        ctx["pay"] = selfservice.pay_summary(emp)
        today = today_ist()
        ctx["days_month"] = workdays.summary(emp.id, today.replace(day=1), today)
        ctx["days_all"] = workdays.summary(emp.id, emp.joining_date, None)
    return render_template("me/index.html", **ctx)


@bp.get("/work")
def work_details():
    """Detailed view of everything assigned: projects, workshops, programs, events, training sessions."""
    from app.services import selfservice
    emp = me_or_404()
    return render_template("me/work.html", emp=emp, pay=selfservice.pay_summary(emp), **selfservice.my_work(emp))


@bp.get("/profile")
def profile():
    """Your details as on file — view only. Admins update them (ask an admin for any change)."""
    from app.models import EmployeeEducation, EmployeeEmergencyContact
    emp = me_or_404()
    ident = db.session.get(EmployeeIdentity, emp.id)
    bank = db.session.scalar(select(EmployeeBankAccount).where(EmployeeBankAccount.employee_id == emp.id,
                                                               EmployeeBankAccount.is_primary.is_(True),
                                                               EmployeeBankAccount.deleted_at.is_(None)))
    docs = db.session.execute(select(FileLink, File).join(File, File.id == FileLink.file_id).where(
        FileLink.entity_type == "employee", FileLink.entity_id == emp.id, FileLink.deleted_at.is_(None))
        .order_by(FileLink.created_at.desc())).all()
    latest = {}
    for link, f in docs:                       # newest file per document type
        latest.setdefault(link.category, f)
    education = db.session.scalars(select(EmployeeEducation).where(EmployeeEducation.employee_id == emp.id)
                                   .order_by(EmployeeEducation.passing_year.desc().nullslast())).all()
    emergency = db.session.scalars(select(EmployeeEmergencyContact)
                                   .where(EmployeeEmergencyContact.employee_id == emp.id)).all()
    from app.blueprints.employees.forms import DOC_CATEGORIES, PhotoForm
    from app.services import agreements as agsvc
    ag = agsvc.get("employee", emp.id)
    return render_template("me/profile.html", emp=emp, ident=ident, bank=bank, docs=docs, latest=latest,
                           doc_labels=dict(DOC_CATEGORIES), education=education, emergency=emergency,
                           photo_form=PhotoForm(), agreement=ag, agreement_eff=agsvc.effective_status(ag),
                           agreement_expiring=agsvc.expiring_soon(ag),
                           agreement_docs=agsvc.documents("employee", emp.id))


@bp.get("/calendar")
def my_calendar():
    from datetime import datetime, timedelta, timezone
    from app.services import meetings
    now = datetime.now(timezone.utc)
    upcoming = meetings.for_user(current_user, now - timedelta(hours=2), now + timedelta(days=120))
    past = meetings.for_user(current_user, now - timedelta(days=60), now - timedelta(hours=2))
    emp = me_or_404()
    work_days = db.session.execute(text("""
        SELECT e.code, e.title, e.type, e.start_date, e.end_date, s.title AS section
        FROM engagement_members m JOIN engagements e ON e.id = m.engagement_id
        LEFT JOIN workshop_sections s ON s.id = m.section_id
        WHERE m.employee_id = :e AND m.removed_at IS NULL AND e.deleted_at IS NULL
          AND coalesce(e.end_date, e.start_date) >= current_date - 7 ORDER BY e.start_date"""),
        {"e": emp.id}).mappings().all()
    return render_template("me/calendar.html", upcoming=upcoming, past=list(reversed(past)),
                           work_days=work_days, now=now)


# ------------------------------------------------------------------ my feedback (admin-approved summaries)

@bp.get("/feedback")
def my_feedback():
    from app.services import feedback as fsvc
    emp = me_or_404()
    return render_template("me/feedback.html", items=fsvc.shared_with(emp))


# ------------------------------------------------------------------ my payslips

@bp.get("/payslips")
def payslips():
    from app.models import Payslip
    emp = me_or_404()
    rows = db.session.scalars(select(Payslip).where(Payslip.employee_id == emp.id,
                                                    Payslip.status.in_(("published", "paid")))
                              .order_by(Payslip.period_start.desc())).all()
    return render_template("me/payslips.html", rows=rows)


@bp.get("/payslips/<uuid:ps_id>/pdf")
def payslip_pdf(ps_id):
    from flask import Response
    from app.models import Payslip
    from app.services.storage import read_bytes
    emp = me_or_404()
    p = db.session.get(Payslip, ps_id)
    if p is None or p.employee_id != emp.id or p.status not in ("published", "paid") or not p.pdf_file_id:
        abort(404)
    resp = Response(read_bytes(db.session.get(File, p.pdf_file_id)), mimetype="application/pdf")
    resp.headers["Content-Disposition"] = f'inline; filename="{p.payslip_no}.pdf"'
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


# ------------------------------------------------------------------ my expense claims

@bp.route("/claims", methods=["GET", "POST"])
def claims():
    import uuid as _uuid
    from flask_wtf import FlaskForm
    from flask_wtf.file import FileField
    from sqlalchemy.exc import IntegrityError
    from wtforms import DateField, DecimalField, HiddenField, SelectField, StringField, TextAreaField
    from wtforms.validators import DataRequired, Length, NumberRange, Optional

    from app.blueprints.engagements.forms import expense_category_choices, option_choices
    from app.utils.widgets import GroupedSelect
    from app.models import Engagement, EngagementMember, Expense
    from app.services import expenses as xsvc
    from app.services.storage import DOCUMENT_TYPES, StorageError, save_upload
    from app.utils.dates import today_ist

    class ClaimForm(FlaskForm):
        expense_date = DateField("Date spent", validators=[DataRequired()])
        category_id = SelectField("Category", choices=[], widget=GroupedSelect())
        description = StringField("What was it for?", validators=[DataRequired(), Length(max=300)])
        amount = DecimalField("Amount (₹)", places=2, validators=[DataRequired(), NumberRange(min=0.01)])
        engagement_id = SelectField("For", choices=[], validators=[Optional()])
        payment_method = SelectField("How you paid", choices=[], validators=[Optional()])
        receipt = FileField("Receipt photo / PDF")
        notes = TextAreaField("Notes", validators=[Optional(), Length(max=500)])
        idempotency_key = HiddenField()

    emp = me_or_404()
    form = ClaimForm()
    form.category_id.choices = expense_category_choices(with_blank=True)
    mine = db.session.scalars(select(Engagement).join(EngagementMember, EngagementMember.engagement_id == Engagement.id)
                              .where(EngagementMember.employee_id == emp.id, EngagementMember.removed_at.is_(None),
                                     Engagement.deleted_at.is_(None)).distinct()).all()
    form.engagement_id.choices = [("", "General")] + [(str(e.id), f"{e.code} · {e.title[:50]}") for e in mine]
    form.payment_method.choices = option_choices("payment_method")
    if request.method == "GET":
        form.expense_date.data = today_ist()
        form.idempotency_key.data = _uuid.uuid4().hex
    if form.validate_on_submit():
        try:
            rf = None
            if form.receipt.data and getattr(form.receipt.data, "filename", ""):
                rf = save_upload(form.receipt.data, allowed=DOCUMENT_TYPES, folder="claims", sensitivity="confidential",
                                 actor=current_user).id
            allowed = {str(e.id) for e in mine}
            eng = form.engagement_id.data if form.engagement_id.data in allowed else None
            xsvc.record_expense(expense_date=form.expense_date.data, category_id=_uuid.UUID(form.category_id.data),
                                description=form.description.data, amount=form.amount.data,
                                paid_source="employee_personal", paid_by_user_id=current_user.id,
                                engagement_id=_uuid.UUID(eng) if eng else None, payment_method=form.payment_method.data,
                                receipt_file_id=rf, notes=form.notes.data, submit_claim=True,
                                idempotency_key=form.idempotency_key.data, actor=current_user)
        except IntegrityError:
            db.session.rollback()
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "error")
            return render_template("me/claims.html", form=form, rows=_my_claims(), labels=xsvc.CLAIM_LABELS)
        else:
            db.session.commit()
            flash("Claim submitted. You'll be notified when it's reviewed.", "success")
        return redirect(url_for("me.claims"))
    return render_template("me/claims.html", form=form, rows=_my_claims(), labels=xsvc.CLAIM_LABELS)


def _my_claims():
    from app.models import Expense
    return db.session.scalars(select(Expense).where(Expense.paid_by_user_id == current_user.id)
                              .order_by(Expense.expense_date.desc(), Expense.created_at.desc())).all()


# ------------------------------------------------------------------ my tasks

@bp.route("/tasks", methods=["GET", "POST"])
def tasks():
    """Everyone's own task page: tasks assigned to me, tasks I created for others, and a form to create one."""
    import uuid as _uuid
    from datetime import date as _date
    from app.blueprints.auth.forms import EmptyForm
    from app.models import Task, TaskComment, User
    from app.services import work
    from app.utils.dates import today_ist
    emp = me_or_404()
    if request.method == "POST":
        if not EmptyForm().validate_on_submit():
            abort(400)
        action = request.form.get("action", "update")
        try:
            if action == "create":
                title = (request.form.get("title") or "").strip()
                if not title:
                    raise work.WorkError("Give the task a title.")
                emp_ids = [x for x in request.form.getlist("assignees") if x]
                user_ids = [x for x in request.form.getlist("admin_assignees") if x]
                if not emp_ids and not user_ids:
                    raise work.WorkError("Choose who should do this task.")
                due = request.form.get("due_date")
                data = {"title": title[:200], "description": request.form.get("description", ""),
                        "priority": request.form.get("priority") if request.form.get("priority") in dict(work.PRIORITIES) else "medium",
                        "status": "todo", "due_date": _date.fromisoformat(due) if due else None, "progress_pct": 0,
                        "engagement_id": None}
                work.save_task(None, data, emp_ids, current_user, user_assignee_ids=user_ids)
                msg = "Task created — the people you picked were notified."
            else:
                task = db.session.get(Task, _uuid.UUID(request.form["task_id"])) or abort(404)
                if action in ("close", "reopen", "comment"):
                    work.creator_update_task(task, current_user, action, request.form.get("comment"))
                    msg = "Task updated."
                else:
                    prog = request.form.get("progress_pct")
                    work.employee_update_task(task, emp, request.form.get("status") or task.status,
                                              int(prog) if prog not in (None, "") else None, request.form.get("comment"),
                                              current_user)
                    msg = "Task updated."
        except (work.WorkError, ValueError, KeyError) as exc:
            db.session.rollback()
            flash(str(exc) or "Check the form.", "error")
        else:
            db.session.commit()
            flash(msg, "success")
        return redirect(url_for("me.tasks", tab=request.form.get("tab") or ("created" if action != "update" else "mine")))
    tab = request.args.get("tab") if request.args.get("tab") in ("mine", "created") else "mine"
    base = """SELECT t.*, e.code AS eng_code, e.title AS eng_title,
               (SELECT u.full_name FROM users u WHERE u.id = t.created_by) AS created_by_name,
               concat_ws(', ',
                 (SELECT string_agg(m.full_name, ', ') FROM task_assignees a JOIN employees m ON m.id = a.employee_id
                   WHERE a.task_id = t.id),
                 (SELECT string_agg(u.full_name, ', ') FROM task_user_assignees ua JOIN users u ON u.id = ua.user_id
                   WHERE ua.task_id = t.id)) AS people
        FROM tasks t LEFT JOIN engagements e ON e.id = t.engagement_id WHERE t.deleted_at IS NULL AND t.archived_at IS NULL"""
    mine = db.session.execute(text(base + """ AND EXISTS (SELECT 1 FROM task_assignees a WHERE a.task_id = t.id
        AND a.employee_id = :e) ORDER BY (t.status = 'completed'), t.due_date NULLS LAST"""), {"e": emp.id}).mappings().all()
    created = db.session.execute(text(base + """ AND t.created_by = :u
        ORDER BY (t.status = 'completed'), t.due_date NULLS LAST, t.created_at DESC"""), {"u": current_user.id}).mappings().all()
    rows = mine + created
    comments = {}
    if rows:
        for c, name in db.session.execute(select(TaskComment, User.full_name).join(User, User.id == TaskComment.user_id)
                                          .where(TaskComment.task_id.in_([r.id for r in rows]))
                                          .order_by(TaskComment.created_at)):
            comments.setdefault(c.task_id, []).append((c, name))
    people = db.session.execute(select(Employee.id, Employee.full_name, Employee.employee_type).where(
        Employee.deleted_at.is_(None), Employee.status == "active", Employee.archived_at.is_(None))
        .order_by(Employee.full_name)).all()
    admins = db.session.execute(select(User.id, User.full_name).where(User.role == "admin", User.status == "active")
                                .order_by(User.full_name)).all()
    return render_template("me/tasks.html", mine=mine, created=created, tab=tab, comments=comments,
                           statuses=work.TASK_STATUSES, priorities=work.PRIORITIES, today=today_ist(),
                           empty=EmptyForm(), people=people, admins=admins, me_id=emp.id)


# ------------------------------------------------------------------ my attendance & leave

@bp.route("/attendance", methods=["GET", "POST"])
def attendance():
    import uuid as _uuid
    from datetime import date as _date

    from app.blueprints.auth.forms import EmptyForm
    from app.models import Attendance, AttendanceCorrection, LeaveRequest, LeaveType
    from app.services import work, workdays
    from app.utils.dates import today_ist
    emp = me_or_404()
    if request.method == "POST":
        if not EmptyForm().validate_on_submit():
            abort(400)
        action = request.form.get("action")
        f = request.form
        try:
            if action in ("in", "out"):
                work.check(emp, current_user, out=action == "out")
                msg = ("Checked in — today is submitted for approval. Add what you worked on below." if action == "in"
                       else "Checked out. See you tomorrow!")
            elif action == "submit_day":
                workdays.submit_day(emp, _date.fromisoformat(f["work_date"]), f["status"], f.get("work_summary"),
                                    f.get("engagement_id"), current_user)
                msg = "Working day submitted for approval."
            elif action == "submit_many":
                picked = [_date.fromisoformat(v) for v in f.getlist("days")]
                done, skipped = workdays.submit_many(emp, picked, f["status"], f.get("work_summary"),
                                                     f.get("engagement_id"), current_user)
                msg = f"{done} day{'s' if done != 1 else ''} submitted for approval."
                if skipped:
                    msg += f" {len(skipped)} already-approved day(s) left unchanged."
            elif action == "correction":
                workdays.request_correction(emp, _date.fromisoformat(f["work_date"]), f["status"],
                                            f.get("work_summary"), f.get("engagement_id"), f.get("reason"),
                                            current_user)
                msg = "Correction requested. An admin will review it."
            elif action == "cancel_correction":
                corr = db.session.get(AttendanceCorrection, _uuid.UUID(f["correction_id"]))
                if corr is None or corr.employee_id != emp.id:
                    abort(404)
                workdays.cancel_correction(corr, current_user)
                msg = "Correction request withdrawn."
            elif action == "leave":
                work.request_leave(emp, {"leave_type_id": _uuid.UUID(f["leave_type_id"]),
                                         "start_date": _date.fromisoformat(f["start_date"]),
                                         "end_date": _date.fromisoformat(f["end_date"]),
                                         "half_day": bool(f.get("half_day")), "reason": f.get("reason")}, current_user)
                msg = "Leave requested. You'll be notified when it's decided."
            elif action == "withdraw":
                req = db.session.get(LeaveRequest, _uuid.UUID(f["request_id"]))
                if req is None or req.employee_id != emp.id:
                    abort(404)
                work.cancel_leave(req, current_user)
                msg = "Leave request withdrawn."
            else:
                abort(400)
        except (work.WorkError, workdays.WorkdayError, ValueError, KeyError) as exc:
            db.session.rollback()
            flash(str(exc) if isinstance(exc, (work.WorkError, workdays.WorkdayError)) else
                  "Fill in the date and the other required details.", "error")
        else:
            db.session.commit()
            flash(msg, "success")
        return redirect(url_for("me.attendance", month=request.args.get("month") or None))
    today = today_ist()
    try:
        month = _date.fromisoformat((request.args.get("month") or today.strftime("%Y-%m")) + "-01")
    except ValueError:
        month = today.replace(day=1)
    import calendar as _cal
    from datetime import timedelta as _td
    last = month.replace(day=_cal.monthrange(month.year, month.month)[1])
    todays = db.session.scalar(select(Attendance).where(Attendance.employee_id == emp.id, Attendance.work_date == today))
    days = db.session.execute(text("""
        SELECT a.*, g.code AS eng_code FROM attendance a LEFT JOIN engagements g ON g.id = a.engagement_id
        WHERE a.employee_id = :e AND a.work_date BETWEEN :s AND :t ORDER BY a.work_date DESC"""),
        {"e": emp.id, "s": month, "t": last}).mappings().all()
    corrections = db.session.execute(text("""SELECT * FROM attendance_corrections WHERE employee_id = :e
        ORDER BY created_at DESC LIMIT 20"""), {"e": emp.id}).mappings().all()
    types = db.session.scalars(select(LeaveType).where(LeaveType.is_active.is_(True)).order_by(LeaveType.code)).all()
    fy = work.fy_start_year(today)
    balances = [(t, *work.balance(emp.id, t, fy)) for t in types]
    leaves = db.session.execute(text("""SELECT r.*, t.name AS type_name FROM leave_requests r JOIN leave_types t ON t.id = r.leave_type_id
        WHERE r.employee_id = :e ORDER BY r.start_date DESC LIMIT 30"""), {"e": emp.id}).mappings().all()
    engagements = db.session.execute(text("""SELECT DISTINCT e.id, e.code, e.title FROM engagements e
        JOIN engagement_members m ON m.engagement_id = e.id AND m.employee_id = :e AND m.removed_at IS NULL
        WHERE e.deleted_at IS NULL AND e.status NOT IN ('cancelled') ORDER BY e.code DESC"""), {"e": emp.id}).all()
    recorded = {r["work_date"]: r for r in days}
    month_days = [month + _td(days=i) for i in range((min(last, today) - month).days + 1)] if month <= today else []
    return render_template("me/attendance.html", todays=todays, days=days, recorded=recorded, month_days=month_days, types=types, balances=balances,
                           leaves=leaves, today=today, fy=fy, empty=EmptyForm(), month=month,
                           prev=(month - _td(days=1)).replace(day=1), nxt=last + _td(days=1),
                           month_sum=workdays.summary(emp.id, month, last),
                           all_sum=workdays.summary(emp.id, emp.joining_date, None), corrections=corrections,
                           statuses=workdays.STATUSES, labels=workdays.STATUS_LABELS, engagements=engagements)

