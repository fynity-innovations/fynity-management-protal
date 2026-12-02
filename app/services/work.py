"""Tasks (PRD §15), attendance & leave (PRD §16), announcements."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from flask import url_for
from sqlalchemy import func, select

from app.extensions import db
from app.models import (Announcement, Attendance, Employee, LeaveBalance, LeaveRequest, LeaveType, Task,
                        TaskAssignee, TaskComment, User)
from app.services import audit
from app.services.notify import notify, notify_admins
from app.utils.dates import now_ist, today_ist

TASK_STATUSES = [("todo", "To do"), ("in_progress", "In progress"), ("under_review", "Under review"),
                 ("completed", "Completed"), ("on_hold", "On hold")]
PRIORITIES = [("low", "Low"), ("medium", "Medium"), ("high", "High"), ("urgent", "Urgent")]


class WorkError(ValueError):
    pass


def _users_of(emp_ids) -> list:
    return [u for u in db.session.scalars(select(Employee.user_id).where(Employee.id.in_(emp_ids))) if u]


# ------------------------------------------------------------------ tasks

def _task_user_ids(task_id) -> set:
    from app.models import TaskUserAssignee
    return set(db.session.scalars(select(TaskUserAssignee.user_id).where(TaskUserAssignee.task_id == task_id)))


def _completion_watchers(task: Task, actor) -> list:
    """Everyone who should hear that a task is finished: all admins + whoever created it (not the person acting)."""
    from app.models import User
    ids = set(db.session.scalars(select(User.id).where(User.role == "admin", User.status == "active")))
    if task.created_by:
        ids.add(task.created_by)
    ids.discard(getattr(actor, "id", None))
    return list(ids)


def save_task(task: Task | None, data: dict, assignee_ids: list, actor, user_assignee_ids: list | None = None) -> Task:
    if data.get("start_date") and data.get("due_date") and data["due_date"] < data["start_date"]:
        raise WorkError("The deadline is before the start date.")
    creating = task is None
    fields = ["title", "description", "engagement_id", "priority", "start_date", "due_date", "status", "progress_pct"]
    if creating:
        task = Task(created_by=actor.id)
        db.session.add(task)
        before, old_assignees = {}, set()
    else:
        before = audit.snapshot(task, fields)
        old_assignees = set(db.session.scalars(select(TaskAssignee.employee_id).where(TaskAssignee.task_id == task.id)))
    was_completed = (not creating) and before.get("status") == "completed"
    note = (data.pop("completion_note", None) or "").strip()
    for k in fields:
        if k in data:
            v = data[k]
            setattr(task, k, (v.strip() or None) if isinstance(v, str) and k != "title" else v)
    task.progress_pct = 100 if task.status == "completed" else (task.progress_pct or 0)
    task.completed_at = datetime.now(timezone.utc) if task.status == "completed" else None
    task.updated_by = actor.id
    db.session.flush()
    new_assignees = {uuid.UUID(str(a)) for a in assignee_ids if a}
    for emp_id in old_assignees - new_assignees:
        db.session.execute(TaskAssignee.__table__.delete().where(TaskAssignee.task_id == task.id,
                                                                 TaskAssignee.employee_id == emp_id))
    for emp_id in new_assignees - old_assignees:
        db.session.add(TaskAssignee(task_id=task.id, employee_id=emp_id))
    added = new_assignees - old_assignees
    if added:
        notify(_users_of(added), "task_assigned", f"New task: {task.title}",
               f"Due {task.due_date:%d-%m-%Y}" if task.due_date else None, link=url_for("me.tasks"),
               entity_type="task", entity_id=task.id)
    if user_assignee_ids is not None:
        from app.models import TaskUserAssignee
        old_u = _task_user_ids(task.id)
        new_u = {uuid.UUID(str(a)) for a in user_assignee_ids if a}
        for uid in old_u - new_u:
            db.session.execute(TaskUserAssignee.__table__.delete().where(TaskUserAssignee.task_id == task.id,
                                                                         TaskUserAssignee.user_id == uid))
        for uid in new_u - old_u:
            db.session.add(TaskUserAssignee(task_id=task.id, user_id=uid))
        added_u = [u for u in new_u - old_u if u != getattr(actor, "id", None)]
        if added_u:
            notify(added_u, "task_assigned", f"New task for you: {task.title}",
                   f"Due {task.due_date:%d-%m-%Y}" if task.due_date else None,
                   link=url_for("tasks.detail", task_id=task.id), entity_type="task", entity_id=task.id)
    if note:
        db.session.add(TaskComment(task_id=task.id, user_id=actor.id,
                                   body=("✅ Completed: " if task.status == "completed" else "") + note))
    if task.status == "completed" and not was_completed:
        who = getattr(actor, "full_name", "Someone")
        notify(_completion_watchers(task, actor), "task_completed", f"Task completed: {task.title}",
               f"{who}: {note}" if note else f"Marked completed by {who}.",
               link=url_for("tasks.detail", task_id=task.id), entity_type="task", entity_id=task.id)
    after = audit.snapshot(task, fields)
    old, new = ({}, after) if creating else audit.changes(before, after)
    if new or added:
        audit.record("create" if creating else "update", "task", task.id, module="tasks", old=old or None,
                     new={**new, **({"assigned": len(added)} if added else {})}, actor=actor)
    return task


def employee_update_task(task: Task, emp: Employee, status: str, progress: int | None, comment: str | None,
                         actor) -> None:
    if not db.session.get(TaskAssignee, (task.id, emp.id)):
        raise WorkError("This task isn't assigned to you.")
    if status not in dict(TASK_STATUSES) or status == "completed":
        status = "under_review" if status == "completed" else status      # admins close tasks after review
    if status == "under_review" and task.status != "under_review" and not (comment or "").strip():
        raise WorkError("Add a short comment about what you completed.")
    old = {"status": task.status, "progress_pct": task.progress_pct}
    task.status = status
    if progress is not None:
        task.progress_pct = max(0, min(100, progress))
    if comment and comment.strip():
        db.session.add(TaskComment(task_id=task.id, user_id=actor.id,
                                   body=("✅ Done: " if status == "under_review" and old["status"] != "under_review" else "")
                                   + comment.strip()))
    audit.record("progress", "task", task.id, module="tasks", actor=actor, old=old,
                 new={"status": task.status, "progress_pct": task.progress_pct})
    if status == "under_review" and old["status"] != "under_review":
        notify(_completion_watchers(task, actor), "task_completed", f"Done, ready for review: {task.title}",
               f"{emp.full_name}: {comment.strip()}", link=url_for("tasks.detail", task_id=task.id),
               entity_type="task", entity_id=task.id)


def creator_update_task(task: Task, actor, action: str, comment: str | None) -> None:
    """The person who created a task (any employee / trainer) can comment on it or close it."""
    if task.created_by != actor.id:
        raise WorkError("Only the person who created this task can change it here.")
    comment = (comment or "").strip()
    if action == "close":
        if not comment:
            raise WorkError("Add a short closing comment.")
        old = task.status
        task.status, task.progress_pct, task.completed_at = "completed", 100, datetime.now(timezone.utc)
        task.updated_by = actor.id
        db.session.add(TaskComment(task_id=task.id, user_id=actor.id, body="✅ Completed: " + comment))
        audit.record("update", "task", task.id, module="tasks", actor=actor, old={"status": old},
                     new={"status": "completed"})
        people = set(_completion_watchers(task, actor)) | set(_users_of(
            db.session.scalars(select(TaskAssignee.employee_id).where(TaskAssignee.task_id == task.id)).all()))
        people |= _task_user_ids(task.id)
        people.discard(actor.id)
        notify(list(people), "task_completed", f"Task completed: {task.title}",
               f"{actor.full_name}: {comment}", link=url_for("tasks.detail", task_id=task.id),
               entity_type="task", entity_id=task.id)
    elif action == "reopen":
        task.status, task.completed_at = "in_progress", None
        audit.record("update", "task", task.id, module="tasks", actor=actor, new={"status": "in_progress"})
        if comment:
            db.session.add(TaskComment(task_id=task.id, user_id=actor.id, body=comment))
    elif comment:
        db.session.add(TaskComment(task_id=task.id, user_id=actor.id, body=comment))
    else:
        raise WorkError("Write a comment.")


def add_comment(task: Task, body: str, actor) -> None:
    if not body.strip():
        raise WorkError("Write a comment.")
    db.session.add(TaskComment(task_id=task.id, user_id=actor.id, body=body.strip()))


# ------------------------------------------------------------------ attendance

def check(emp: Employee, actor, out: bool = False) -> Attendance:
    today = today_ist()
    row = db.session.scalar(select(Attendance).where(Attendance.employee_id == emp.id, Attendance.work_date == today))
    now = datetime.now(timezone.utc)
    if not out:
        if row and row.check_in:
            raise WorkError("You've already checked in today.")
        if row is not None and row.approval_status == "approved":
            raise WorkError("Today is already recorded and approved.")
        row = row or Attendance(employee_id=emp.id, work_date=today, status="present", source="web")
        row.check_in = now
        row.approval_status, row.submitted_at = "submitted", now      # checking in submits the day for approval
        db.session.add(row)
        db.session.flush()
        from app.services.workdays import _log, _vals
        _log(row, emp.id, today, "submitted", None, _vals(row), "Checked in", actor)
    else:
        if row is None or row.check_in is None:
            raise WorkError("Check in first.")
        if row.check_out:
            raise WorkError("You've already checked out today.")
        row.check_out = now
        row.work_minutes = int((now - row.check_in).total_seconds() // 60)
        if row.work_minutes < 240 and row.status == "present":
            row.status = "half_day"
    row.updated_by = actor.id
    return row


def mark(emp_id, work_date: date, status: str, note: str | None, actor) -> Attendance:
    """Admin sets a day (kept for older callers; see services/workdays.admin_set_day)."""
    from app.services.workdays import admin_set_day
    return admin_set_day(emp_id, work_date, status, None, None, note, actor)


# ------------------------------------------------------------------ leave

def fy_start_year(d: date) -> int:
    return d.year if d.month >= 4 else d.year - 1


def leave_days(start: date, end: date, half_day: bool) -> Decimal:
    days = sum(1 for i in range((end - start).days + 1) if (start + timedelta(days=i)).weekday() != 6)  # Sundays off
    return Decimal("0.5") if half_day and days == 1 else Decimal(days)


def balance(emp_id, leave_type: LeaveType, fy: int) -> tuple[Decimal | None, Decimal]:
    used = db.session.scalar(select(func.coalesce(func.sum(LeaveRequest.days), 0)).where(
        LeaveRequest.employee_id == emp_id, LeaveRequest.leave_type_id == leave_type.id,
        LeaveRequest.status.in_(("pending", "approved")),
        LeaveRequest.start_date >= date(fy, 4, 1), LeaveRequest.start_date <= date(fy + 1, 3, 31))) or Decimal("0")
    if leave_type.annual_quota is None:
        return None, used
    alloc = db.session.get(LeaveBalance, (emp_id, leave_type.id, fy))
    quota = alloc.allocated if alloc else leave_type.annual_quota
    return quota - used, used


def request_leave(emp: Employee, data: dict, actor) -> LeaveRequest:
    start, end = data["start_date"], data["end_date"]
    if end < start:
        raise WorkError("The end date is before the start date.")
    lt = db.session.get(LeaveType, data["leave_type_id"])
    if lt is None or not lt.is_active:
        raise WorkError("Choose a leave type.")
    half = bool(data.get("half_day")) and start == end
    days = leave_days(start, end, half)
    if days <= 0:
        raise WorkError("Those dates are all Sundays.")
    overlap = db.session.scalar(select(LeaveRequest.id).where(
        LeaveRequest.employee_id == emp.id, LeaveRequest.status.in_(("pending", "approved")),
        LeaveRequest.start_date <= end, LeaveRequest.end_date >= start))
    if overlap:
        raise WorkError("You already have leave on some of these dates.")
    remaining, _ = balance(emp.id, lt, fy_start_year(start))
    if remaining is not None and days > remaining:
        raise WorkError(f"Only {remaining} day(s) of {lt.name} left this year.")
    req = LeaveRequest(employee_id=emp.id, leave_type_id=lt.id, start_date=start, end_date=end, half_day=half,
                       days=days, reason=(data.get("reason") or "").strip() or None,
                       document_file_id=data.get("document_file_id"))
    db.session.add(req)
    db.session.flush()
    audit.record("request_leave", "leave_request", req.id, module="leave", actor=actor,
                 new={"type": lt.code, "from": start, "to": end, "days": days})
    notify_admins("leave_requested", f"Leave request: {emp.full_name}",
                  f"{lt.name} · {start:%d-%m-%Y} to {end:%d-%m-%Y} ({days} day{'s' if days != 1 else ''})",
                  link=url_for("attendance.leave"), entity_type="leave_request", entity_id=req.id, email=False)
    return req


def decide_leave(req: LeaveRequest, approve: bool, note: str | None, actor) -> None:
    if req.status != "pending":
        raise WorkError("This request was already decided.")
    if not approve and not (note or "").strip():
        raise WorkError("Give a reason for rejecting.")
    req.status = "approved" if approve else "rejected"
    req.reviewed_by, req.reviewed_at, req.review_note = actor.id, datetime.now(timezone.utc), (note or "").strip() or None
    if approve:
        d = req.start_date
        while d <= req.end_date:
            if d.weekday() != 6:
                row = db.session.scalar(select(Attendance).where(Attendance.employee_id == req.employee_id,
                                                                 Attendance.work_date == d))
                if row is None:
                    db.session.add(Attendance(employee_id=req.employee_id, work_date=d, status="leave", source="admin",
                                              note="Approved leave", updated_by=actor.id))
            d += timedelta(days=1)
    audit.record("approve_leave" if approve else "reject_leave", "leave_request", req.id, module="leave", actor=actor,
                 reason=req.review_note)
    emp = db.session.get(Employee, req.employee_id)
    if emp.user_id:
        notify([emp.user_id], "leave_" + req.status, f"Your leave was {req.status}",
               f"{req.start_date:%d-%m-%Y} to {req.end_date:%d-%m-%Y}" + (f" — {req.review_note}" if req.review_note else ""),
               link=url_for("me.attendance"), entity_type="leave_request", entity_id=req.id)


def cancel_leave(req: LeaveRequest, actor) -> None:
    if req.status != "pending":
        raise WorkError("Only pending requests can be withdrawn.")
    req.status = "cancelled"
    audit.record("cancel_leave", "leave_request", req.id, module="leave", actor=actor)


# ------------------------------------------------------------------ announcements

def publish_announcement(title: str, body: str, audience: str, actor) -> Announcement:
    a = Announcement(title=title.strip(), body=body.strip(), audience=audience,
                     published_at=datetime.now(timezone.utc), created_by=actor.id)
    db.session.add(a)
    db.session.flush()
    roles = {"all": ("admin", "employee"), "admins": ("admin",), "employees": ("employee",)}[audience]
    users = db.session.scalars(select(User).where(User.role.in_(roles), User.status == "active")).all()
    notify(users, "announcement", f"Announcement: {a.title}", a.body[:280], link=url_for("notifications.index"),
           entity_type="announcement", entity_id=a.id)
    audit.record("publish", "announcement", a.id, module="announcements", actor=actor, new={"title": a.title})
    return a


def latest_announcements(role: str, limit: int = 3) -> list[Announcement]:
    aud = ("all", "admins") if role == "admin" else ("all", "employees")
    return db.session.scalars(select(Announcement).where(Announcement.audience.in_(aud),
                                                         Announcement.published_at.is_not(None))
                              .order_by(Announcement.published_at.desc()).limit(limit)).all()
