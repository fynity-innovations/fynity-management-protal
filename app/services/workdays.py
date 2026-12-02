"""Working days: trainers submit their day, admins approve / reject / edit, corrections need approval.

Every change writes an append-only attendance_history row (DB trigger blocks edits/deletes), so the
complete trail of submitted, edited and approved values is always available.

Counting: present / WFH / on-duty = 1 working day, half day = 0.5. Only *approved* days count.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

from flask import url_for
from sqlalchemy import func, select, text

from app.extensions import db
from app.models import Attendance, AttendanceCorrection, AttendanceHistory, Employee, Engagement, User
from app.services import audit
from app.utils.dates import today_ist

STATUSES = [("present", "Present"), ("wfh", "Work from home"), ("on_duty", "On duty / at client site"),
            ("half_day", "Half day"), ("leave", "Leave"), ("absent", "Absent")]
STATUS_LABELS = dict(STATUSES)
DAY_VALUE = {"present": Decimal("1"), "wfh": Decimal("1"), "on_duty": Decimal("1"), "half_day": Decimal("0.5"),
             "leave": Decimal("0"), "absent": Decimal("0")}
TRACKED = ("status", "work_summary", "engagement_id", "approval_status")


class WorkdayError(ValueError):
    pass


def _now():
    return datetime.now(timezone.utc)


def _vals(row: Attendance | None) -> dict | None:
    if row is None:
        return None
    return {"status": row.status, "work_summary": row.work_summary,
            "engagement_id": str(row.engagement_id) if row.engagement_id else None,
            "approval_status": row.approval_status}


def _log(row: Attendance | None, emp_id, work_date: date, action: str, old: dict | None, new: dict | None,
         note: str | None, actor) -> None:
    db.session.add(AttendanceHistory(attendance_id=row.id if row else None, employee_id=emp_id, work_date=work_date,
                                     action=action, old_values=old, new_values=new, note=(note or "").strip() or None,
                                     actor_user_id=actor.id if actor else None))


def _check(status: str, work_date: date) -> None:
    if status not in STATUS_LABELS:
        raise WorkdayError("Choose a status for the day.")
    if work_date > today_ist():
        raise WorkdayError("You can't submit a future date.")


def _row(emp_id, work_date: date) -> Attendance | None:
    return db.session.scalar(select(Attendance).where(Attendance.employee_id == emp_id,
                                                      Attendance.work_date == work_date).with_for_update())


def _engagement_ok(emp_id, engagement_id) -> uuid.UUID | None:
    """A trainer can only log days against engagements they're assigned to."""
    if not engagement_id:
        return None
    eid = uuid.UUID(str(engagement_id))
    ok = db.session.execute(text("""SELECT 1 FROM engagement_members WHERE employee_id = :e AND engagement_id = :g
                                    AND removed_at IS NULL LIMIT 1"""), {"e": emp_id, "g": eid}).first()
    if not ok:
        raise WorkdayError("Pick one of your assigned workshops / projects.")
    return eid


# ------------------------------------------------------------------ trainer side

def submit_day(emp: Employee, work_date: date, status: str, summary: str | None, engagement_id, actor) -> Attendance:
    """Trainer submits (or re-submits a rejected / pending) working day for approval."""
    _check(status, work_date)
    summary = (summary or "").strip()
    if status in ("present", "wfh", "on_duty", "half_day") and not summary:
        raise WorkdayError("Add a short note on what you worked on.")
    eid = _engagement_ok(emp.id, engagement_id)
    row = _row(emp.id, work_date)
    if row is not None and row.approval_status == "approved":
        raise WorkdayError("That day is already approved. Use “Request correction” to change it.")
    old = _vals(row)
    if row is None:
        row = Attendance(employee_id=emp.id, work_date=work_date, status=status, source="web")
        db.session.add(row)
    row.status, row.work_summary, row.engagement_id = status, summary or None, eid
    row.approval_status, row.submitted_at, row.review_note = "submitted", _now(), None
    row.approved_by = row.approved_at = None
    row.updated_by = actor.id
    db.session.flush()
    _log(row, emp.id, work_date, "resubmitted" if old else "submitted", old, _vals(row), None, actor)
    return row


def submit_many(emp: Employee, dates: list[date], status: str, summary: str | None, engagement_id,
                actor) -> tuple[int, list[date]]:
    """Submit several days at once (e.g. a whole past month). Approved days are skipped, not changed."""
    if not dates:
        raise WorkdayError("Tick at least one day.")
    if len(dates) > 62:
        raise WorkdayError("Submit at most two months at a time.")
    done, skipped = 0, []
    for d in sorted(set(dates)):
        existing = _row(emp.id, d)
        if existing is not None and existing.approval_status == "approved":
            skipped.append(d)
            continue
        submit_day(emp, d, status, summary, engagement_id, actor)
        done += 1
    return done, skipped


def request_correction(emp: Employee, work_date: date, status: str, summary: str | None, engagement_id,
                       reason: str, actor) -> AttendanceCorrection:
    _check(status, work_date)
    if not (reason or "").strip():
        raise WorkdayError("Explain why the day needs correcting.")
    eid = _engagement_ok(emp.id, engagement_id)
    row = _row(emp.id, work_date)
    if db.session.scalar(select(AttendanceCorrection.id).where(AttendanceCorrection.employee_id == emp.id,
                                                               AttendanceCorrection.work_date == work_date,
                                                               AttendanceCorrection.status == "pending")):
        raise WorkdayError("A correction for that day is already waiting for approval.")
    corr = AttendanceCorrection(attendance_id=row.id if row else None, employee_id=emp.id, work_date=work_date,
                                requested_status=status, requested_summary=(summary or "").strip() or None,
                                requested_engagement_id=eid, reason=reason.strip(), requested_by=actor.id)
    db.session.add(corr)
    db.session.flush()
    _log(row, emp.id, work_date, "correction_requested", _vals(row),
         {"status": status, "work_summary": corr.requested_summary,
          "engagement_id": str(eid) if eid else None}, reason, actor)
    from app.services.notify import notify_admins
    notify_admins("attendance_correction", f"Attendance correction: {emp.full_name}",
                  f"{emp.full_name} asked to change {work_date:%d-%m-%Y} to {STATUS_LABELS[status]}.",
                  link=url_for("attendance.approvals"), entity_type="attendance_correction", entity_id=corr.id)
    return corr


def cancel_correction(corr: AttendanceCorrection, actor) -> None:
    if corr.status != "pending":
        raise WorkdayError("Only pending requests can be withdrawn.")
    corr.status = "cancelled"


# ------------------------------------------------------------------ admin side

def review(row: Attendance, approve: bool, note: str | None, actor) -> None:
    if row.approval_status == ("approved" if approve else "rejected"):
        return
    if not approve and not (note or "").strip():
        raise WorkdayError("Add a reason when rejecting a day.")
    old = _vals(row)
    row.approval_status = "approved" if approve else "rejected"
    row.approved_by, row.approved_at = actor.id, _now()
    row.review_note = (note or "").strip() or None
    row.updated_by = actor.id
    _log(row, row.employee_id, row.work_date, "approved" if approve else "rejected", old, _vals(row), note, actor)
    if not approve:
        _tell_employee(row.employee_id, "Working day rejected",
                       f"{row.work_date:%d-%m-%Y} was not approved: {row.review_note}")


def review_many(ids: list[uuid.UUID], actor) -> int:
    n = 0
    for row in db.session.scalars(select(Attendance).where(Attendance.id.in_(ids),
                                                           Attendance.approval_status == "submitted")):
        review(row, True, None, actor)
        n += 1
    return n


def admin_set_day(emp_id, work_date: date, status: str, summary: str | None, engagement_id, note: str | None,
                  actor) -> Attendance:
    """Admin adds or edits a day directly (counts as approved). The old values stay in the history."""
    if status not in STATUS_LABELS:
        raise WorkdayError("Choose a status for the day.")
    row = _row(emp_id, work_date)
    old = _vals(row)
    if row is None:
        row = Attendance(employee_id=emp_id, work_date=work_date, status=status, source="admin")
        db.session.add(row)
    row.status = status
    if summary is not None:
        row.work_summary = summary.strip() or None
    if engagement_id is not None:
        row.engagement_id = uuid.UUID(str(engagement_id)) if engagement_id else None
    row.note = (note or "").strip() or row.note
    row.approval_status, row.approved_by, row.approved_at = "approved", actor.id, _now()
    row.updated_by = actor.id
    db.session.flush()
    _log(row, emp_id, work_date, "edited" if old else "created_by_admin", old, _vals(row), note, actor)
    audit.record("correct" if old else "mark", "attendance", row.id, module="attendance", actor=actor, old=old,
                 new={"status": status, "date": work_date}, reason=note)
    return row


def decide_correction(corr: AttendanceCorrection, approve: bool, note: str | None, actor) -> None:
    if corr.status != "pending":
        raise WorkdayError("This request was already decided.")
    if not approve and not (note or "").strip():
        raise WorkdayError("Add a reason when rejecting a correction.")
    corr.status = "approved" if approve else "rejected"
    corr.reviewed_by, corr.reviewed_at, corr.review_note = actor.id, _now(), (note or "").strip() or None
    row = _row(corr.employee_id, corr.work_date)
    if approve:
        old = _vals(row)
        if row is None:
            row = Attendance(employee_id=corr.employee_id, work_date=corr.work_date, status=corr.requested_status,
                             source="web")
            db.session.add(row)
        row.status, row.work_summary = corr.requested_status, corr.requested_summary
        row.engagement_id = corr.requested_engagement_id
        row.approval_status, row.approved_by, row.approved_at = "approved", actor.id, _now()
        row.updated_by = actor.id
        db.session.flush()
        corr.attendance_id = row.id
        _log(row, corr.employee_id, corr.work_date, "correction_approved", old, _vals(row), note, actor)
    else:
        _log(row, corr.employee_id, corr.work_date, "correction_rejected", _vals(row), None, note, actor)
    _tell_employee(corr.employee_id, f"Correction {'approved' if approve else 'rejected'}",
                   f"Your correction for {corr.work_date:%d-%m-%Y} was {corr.status}."
                   + (f" Note: {corr.review_note}" if corr.review_note else ""))


def _tell_employee(emp_id, title: str, body: str) -> None:
    emp = db.session.get(Employee, emp_id)
    if emp is None or not emp.user_id:
        return
    from app.services.notify import notify
    notify([emp.user_id], "attendance", title, body, link=url_for("me.attendance"))


# ------------------------------------------------------------------ numbers

@dataclass
class DaySummary:
    approved_days: Decimal
    pending: int
    rejected: int
    leave: int
    absent: int
    corrections_pending: int


def summary(emp_id, start: date | None = None, end: date | None = None) -> DaySummary:
    where = "employee_id = :e" + (" AND work_date >= :s" if start else "") + (" AND work_date <= :t" if end else "")
    r = db.session.execute(text(f"""
        SELECT coalesce(sum(CASE WHEN approval_status = 'approved' THEN
                   CASE status WHEN 'half_day' THEN 0.5 WHEN 'present' THEN 1 WHEN 'wfh' THEN 1 WHEN 'on_duty' THEN 1
                   ELSE 0 END ELSE 0 END), 0) AS approved_days,
               count(*) FILTER (WHERE approval_status = 'submitted') AS pending,
               count(*) FILTER (WHERE approval_status = 'rejected') AS rejected,
               count(*) FILTER (WHERE approval_status = 'approved' AND status = 'leave') AS leave,
               count(*) FILTER (WHERE approval_status = 'approved' AND status = 'absent') AS absent
        FROM attendance WHERE {where}"""), {"e": emp_id, "s": start, "t": end}).mappings().one()
    corr = db.session.scalar(select(func.count()).select_from(AttendanceCorrection).where(
        AttendanceCorrection.employee_id == emp_id, AttendanceCorrection.status == "pending"))
    return DaySummary(Decimal(r["approved_days"]), r["pending"], r["rejected"], r["leave"], r["absent"], corr)


def team_totals(start: date, end: date) -> dict:
    """{employee_id: {approved_days, pending, rejected}} for the admin register."""
    rows = db.session.execute(text("""
        SELECT employee_id,
               coalesce(sum(CASE WHEN approval_status = 'approved' THEN
                   CASE status WHEN 'half_day' THEN 0.5 WHEN 'present' THEN 1 WHEN 'wfh' THEN 1 WHEN 'on_duty' THEN 1
                   ELSE 0 END ELSE 0 END), 0) AS approved_days,
               count(*) FILTER (WHERE approval_status = 'submitted') AS pending,
               count(*) FILTER (WHERE approval_status = 'rejected') AS rejected
        FROM attendance WHERE work_date BETWEEN :s AND :t GROUP BY employee_id"""), {"s": start, "t": end}).mappings()
    return {r["employee_id"]: r for r in rows}


def history(emp_id, limit: int = 200) -> list:
    return db.session.execute(text("""
        SELECT h.*, u.full_name AS actor_name FROM attendance_history h LEFT JOIN users u ON u.id = h.actor_user_id
        WHERE h.employee_id = :e ORDER BY h.created_at DESC LIMIT :n"""), {"e": emp_id, "n": limit}).mappings().all()


def engagement_names() -> dict:
    return {str(e.id): f"{e.code} · {e.title}" for e in db.session.scalars(select(Engagement))}
