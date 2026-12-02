"""Operations → Tasks (admin). Employees work on their tasks from /me/tasks."""
from __future__ import annotations

import uuid

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from flask_wtf import FlaskForm
from sqlalchemy import select, text
from wtforms import DateField, IntegerField, SelectField, SelectMultipleField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, NumberRange, Optional

from app.blueprints.auth.forms import EmptyForm
from app.blueprints.engagements.forms import employee_choices
from app.blueprints.expenses import engagement_choices
from app.extensions import db
from app.models import Employee, Task, TaskAssignee, TaskComment, User
from app.security.decorators import require_admin
from app.services import work
from app.utils.dates import today_ist

bp = Blueprint("tasks", __name__, url_prefix="/tasks")
bp.before_request(require_admin)


class TaskForm(FlaskForm):
    title = StringField("Task", validators=[DataRequired(), Length(max=200)])
    description = TextAreaField("Details", validators=[Optional(), Length(max=4000)])
    engagement_id = SelectField("Linked to", choices=[], validators=[Optional()])
    assignees = SelectMultipleField("Assign to", choices=[], validators=[Optional()])
    priority = SelectField("Priority", choices=work.PRIORITIES, default="medium")
    status = SelectField("Status", choices=work.TASK_STATUSES, default="todo")
    start_date = DateField("Start", validators=[Optional()])
    due_date = DateField("Deadline", validators=[Optional()])
    progress_pct = IntegerField("Progress %", default=0, validators=[Optional(), NumberRange(min=0, max=100)])
    admin_assignees = SelectMultipleField("Assign to admins", choices=[], validators=[Optional()])
    completion_note = TextAreaField("Completion comment", validators=[Optional(), Length(max=2000)],
                                    description="Saved as a comment and sent with the “task completed” notification.")

    def load(self):
        self.engagement_id.choices = engagement_choices()
        self.assignees.choices = employee_choices()[1:]
        self.admin_assignees.choices = [(str(u.id), u.full_name) for u in db.session.scalars(
            select(User).where(User.role == "admin", User.status != "deactivated").order_by(User.full_name))]
        return self


@bp.get("/mine")
def my():
    """An admin's own tasks: assigned to them, or created by them."""
    return index(force_mine=True)


@bp.get("/")
def index(force_mine: bool = False):
    from app.utils.params import as_uuid
    f = {k: request.args.get(k) or "" for k in ("status", "who", "q", "priority", "engagement", "show", "mine")}
    if force_mine:
        f["mine"] = "1"
    f["show"] = f["show"] if f["show"] in ("current", "archived", "all") else "current"
    where, params = ["t.deleted_at IS NULL"], {}
    if f["show"] == "current":
        where.append("t.archived_at IS NULL")
    elif f["show"] == "archived":
        where.append("t.archived_at IS NOT NULL")
    if f["priority"] in ("low", "medium", "high", "urgent"):
        where.append("t.priority = :pr"); params["pr"] = f["priority"]
    else:
        f["priority"] = ""
    if as_uuid(f["engagement"]):
        where.append("t.engagement_id = :eng"); params["eng"] = as_uuid(f["engagement"])
    else:
        f["engagement"] = ""
    if f["status"] == "open":
        where.append("t.status NOT IN ('completed')")
    elif f["status"] == "overdue":
        where.append("t.status <> 'completed' AND t.due_date < :today"); params["today"] = today_ist()
    elif f["status"]:
        where.append("t.status = :st"); params["st"] = f["status"]
    if as_uuid(f["who"]):
        where.append("EXISTS (SELECT 1 FROM task_assignees a WHERE a.task_id = t.id AND a.employee_id = :who)")
        params["who"] = as_uuid(f["who"])
    else:
        f["who"] = ""
    if f["q"]:
        where.append("(t.title ILIKE :q OR e.code ILIKE :q)"); params["q"] = f"%{f['q']}%"
    if f["mine"]:
        where.append("(t.created_by = :me OR EXISTS (SELECT 1 FROM task_user_assignees ua "
                     "WHERE ua.task_id = t.id AND ua.user_id = :me))")
        params["me"] = current_user.id
    rows = db.session.execute(text(f"""
        SELECT t.*, e.code AS eng_code,
               concat_ws(', ',
                 (SELECT string_agg(m.full_name, ', ' ORDER BY m.full_name) FROM task_assignees a
                    JOIN employees m ON m.id = a.employee_id WHERE a.task_id = t.id),
                 (SELECT string_agg(u.full_name || ' (admin)', ', ' ORDER BY u.full_name) FROM task_user_assignees ua
                    JOIN users u ON u.id = ua.user_id WHERE ua.task_id = t.id)) AS people,
               (SELECT u.full_name FROM users u WHERE u.id = t.created_by) AS created_by_name
        FROM tasks t LEFT JOIN engagements e ON e.id = t.engagement_id WHERE {' AND '.join(where)}
        ORDER BY (t.status = 'completed'), t.due_date NULLS LAST, t.created_at DESC LIMIT 300"""), params).mappings().all()
    stats = db.session.execute(text("""
        SELECT count(*) FILTER (WHERE status <> 'completed') open, count(*) FILTER (WHERE status = 'completed') done,
               count(*) FILTER (WHERE status <> 'completed' AND due_date < :today) overdue,
               count(*) FILTER (WHERE status = 'under_review') review,
               count(*) FILTER (WHERE status <> 'completed' AND EXISTS (SELECT 1 FROM task_user_assignees ua
                                WHERE ua.task_id = tasks.id AND ua.user_id = :me)) mine
        FROM tasks WHERE deleted_at IS NULL AND archived_at IS NULL"""),
        {"today": today_ist(), "me": current_user.id}).mappings().one()
    load = db.session.execute(text("""
        SELECT m.full_name, count(*) FILTER (WHERE t.status <> 'completed') open, count(*) FILTER (WHERE t.status = 'completed') done
        FROM task_assignees a JOIN tasks t ON t.id = a.task_id AND t.deleted_at IS NULL AND t.archived_at IS NULL
        JOIN employees m ON m.id = a.employee_id
        GROUP BY m.full_name ORDER BY 2 DESC LIMIT 10""")).mappings().all()
    engs = db.session.execute(text("""SELECT DISTINCT e.id, e.code, e.title FROM engagements e JOIN tasks t
        ON t.engagement_id = e.id AND t.deleted_at IS NULL ORDER BY e.code DESC""")).all()
    return render_template("tasks/index.html", rows=rows, stats=stats, load=load, f=f, today=today_ist(), force_mine=force_mine,
                           people=employee_choices()[1:], statuses=dict(work.TASK_STATUSES), engs=engs)


@bp.post("/<uuid:task_id>/archive")
def archive(task_id: uuid.UUID):
    from datetime import datetime, timezone

    from app.blueprints.auth.forms import EmptyForm
    from app.services import audit
    if not EmptyForm().validate_on_submit():
        abort(400)
    task = db.session.get(Task, task_id)
    if task is None or task.deleted_at is not None:
        abort(404)
    task.archived_at = None if task.archived_at else datetime.now(timezone.utc)
    audit.record("archive" if task.archived_at else "restore", "task", task.id, module="tasks")
    db.session.commit()
    flash(f"Task {'archived' if task.archived_at else 'restored'}.", "success")
    return redirect(url_for("tasks.detail", task_id=task.id))


@bp.route("/new", methods=["GET", "POST"])
@bp.route("/<uuid:task_id>", methods=["GET", "POST"])
def detail(task_id: uuid.UUID | None = None):
    task = db.session.get(Task, task_id) if task_id else None
    if task_id and (task is None or task.deleted_at):
        abort(404)
    form = TaskForm(obj=task).load()
    if request.method == "GET":
        if task:
            form.engagement_id.data = str(task.engagement_id or "")
            form.assignees.data = [str(x) for x in db.session.scalars(
                select(TaskAssignee.employee_id).where(TaskAssignee.task_id == task.id))]
            form.admin_assignees.data = [str(x) for x in work._task_user_ids(task.id)]
        elif request.args.get("engagement_id"):
            form.engagement_id.data = request.args["engagement_id"]
    if request.method == "POST" and request.form.get("comment") is not None and task:
        try:
            work.add_comment(task, request.form.get("comment", ""), current_user)
            db.session.commit()
        except work.WorkError as exc:
            flash(str(exc), "error")
        return redirect(url_for("tasks.detail", task_id=task.id, _anchor="comments"))
    if form.validate_on_submit():
        try:
            data = {k: getattr(form, k).data for k in ("title", "description", "priority", "status", "start_date",
                                                       "due_date", "progress_pct")}
            data["engagement_id"] = uuid.UUID(form.engagement_id.data) if form.engagement_id.data else None
            data["completion_note"] = form.completion_note.data
            if (data["status"] == "completed" and (task is None or task.status != "completed")
                    and not (form.completion_note.data or "").strip()):
                raise work.WorkError("Add a completion comment — it's sent with the “task completed” notification.")
            saved = work.save_task(task, data, form.assignees.data, current_user,
                                   user_assignee_ids=form.admin_assignees.data)
        except work.WorkError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Task saved.", "success")
            return redirect(url_for("tasks.detail", task_id=saved.id))
    comments, track = [], []
    if task:
        comments = db.session.execute(select(TaskComment, User.full_name).join(User, User.id == TaskComment.user_id)
                                      .where(TaskComment.task_id == task.id).order_by(TaskComment.created_at)).all()
        from app.models import ActivityLog
        track = db.session.scalars(select(ActivityLog).where(ActivityLog.entity_type == "task",
                                                             ActivityLog.entity_id == task.id)
                                   .order_by(ActivityLog.occurred_at.desc()).limit(40)).all()
    return render_template("tasks/detail.html", form=form, task=task, comments=comments, track=track,
                           statuses=dict(work.TASK_STATUSES), today=today_ist())


# ------------------------------------------------------------------ announcements

class AnnouncementForm(FlaskForm):
    title = StringField("Title", validators=[DataRequired(), Length(max=150)])
    body = TextAreaField("Message", validators=[DataRequired(), Length(max=3000)])
    audience = SelectField("Who sees it", choices=[("all", "Everyone"), ("employees", "Employees & trainers"),
                                                   ("admins", "Administrators")])


@bp.route("/announcements", methods=["GET", "POST"])
def announcements():
    from app.models import Announcement
    form = AnnouncementForm()
    if form.validate_on_submit():
        work.publish_announcement(form.title.data, form.body.data, form.audience.data, current_user)
        db.session.commit()
        flash("Announcement published and sent as a notification.", "success")
        return redirect(url_for("tasks.announcements"))
    rows = db.session.scalars(select(Announcement).order_by(Announcement.published_at.desc()).limit(50)).all()
    names = dict(db.session.execute(select(User.id, User.full_name)).all())
    return render_template("tasks/announcements.html", form=form, rows=rows, names=names)
