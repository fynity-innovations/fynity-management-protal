"""Projects, workshops, programs and events (one table, `type` column) — PRD §5, §6, §7."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select, text

from app.extensions import db
from app.models import (Client, Engagement, EngagementMember, EngagementUpdate, PaymentPhase, ReceiptAllocation,
                        WorkshopDetails, WorkshopSection, WorkshopSectionSkill)
from app.services import audit
from app.services.numbering import next_number
from app.services.receipts import engagement_received, phase_received
from app.utils.dates import today_ist

TYPES = {
    "project":  {"label": "Project",  "plural": "Projects",  "endpoint": "projects"},
    "workshop": {"label": "Workshop", "plural": "Workshops", "endpoint": "workshops"},
    "program":  {"label": "Program",  "plural": "Programs",  "endpoint": "programs"},
    "event":    {"label": "Event",    "plural": "Events",    "endpoint": "events"},
}
STATUSES = [("upcoming", "Upcoming"), ("active", "Active / running"), ("on_hold", "On hold"),
            ("completed", "Completed"), ("cancelled", "Cancelled")]
ENG_FIELDS = ["title", "description", "category", "client_id", "primary_contact_id", "coordinator_id", "start_date",
              "end_date", "actual_end_date", "status", "delivery_mode", "location", "participant_count",
              "contract_value", "tax_rate_id", "notes"]
SECTION_FIELDS = ["title", "location", "description", "branch", "academic_year", "student_count", "trainer_id", "start_date",
                  "end_date", "budget", "per_student_cost", "delivery_mode", "status"]


SECTION_TYPES = ("workshop", "program")      # workshops have sections, programs have centres


def section_of(eng_id, section_id):
    """The live section / centre of this engagement, or None. Raises if it belongs to something else."""
    sid = _uuid(section_id)
    if sid is None:
        return None
    s = db.session.get(WorkshopSection, sid)
    if s is None or s.engagement_id != eng_id or s.deleted_at is not None:
        raise EngagementError("That centre / section doesn't belong to this record.")
    return s


class EngagementError(ValueError):
    pass


def _uuid(v):
    if v in (None, "", "None"):
        return None
    return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))


def _money(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.01"))


def get(eng_id, etype: str) -> Engagement | None:
    eng = db.session.get(Engagement, eng_id)
    return eng if eng is not None and eng.type == etype and eng.deleted_at is None else None


# ------------------------------------------------------------------ engagement

def save(eng: Engagement | None, etype: str, data: dict, actor) -> Engagement:
    values = {k: data.get(k) for k in ENG_FIELDS if k in data}
    for k in ("client_id", "primary_contact_id", "coordinator_id", "tax_rate_id"):
        if k in values:
            values[k] = _uuid(values[k])
    for k, v in list(values.items()):
        if isinstance(v, str):
            values[k] = v.strip() or None
    values["contract_value"] = _money(values.get("contract_value"))
    if values["contract_value"] < 0:
        raise EngagementError("Contract value can't be negative.")
    if values.get("start_date") and values.get("end_date") and values["end_date"] < values["start_date"]:
        raise EngagementError("End date is before the start date.")
    if values.get("client_id"):
        client = db.session.get(Client, values["client_id"])
        if client is None or client.deleted_at is not None:
            raise EngagementError("Choose an existing client.")
    creating = eng is None
    if not creating:
        received = engagement_received(eng.id)
        if values["contract_value"] < received:
            raise EngagementError(f"Contract value can't be less than the ₹{received:,.2f} already received.")
        phases_total = _phases_total(eng.id)
        if values["contract_value"] and phases_total > values["contract_value"]:
            raise EngagementError(f"Payment phases add up to ₹{phases_total:,.2f}, more than the new contract value. "
                                  "Reduce the phases first.")

    if creating:
        eng = Engagement(type=etype, created_by=actor.id,
                         code=next_number(f"ENG_{etype.upper()}", values.get("start_date") or today_ist()))
        db.session.add(eng)
        before = {}
    else:
        before = audit.snapshot(eng, ENG_FIELDS)
    for k, v in values.items():
        setattr(eng, k, v)
    eng.updated_by = actor.id
    db.session.flush()

    if etype == "workshop":
        wd = db.session.get(WorkshopDetails, eng.id) or WorkshopDetails(engagement_id=eng.id)
        wd.per_student_cost = _money(data.get("per_student_cost")) if data.get("per_student_cost") not in (None, "") else None
        db.session.add(wd)

    after = audit.snapshot(eng, ENG_FIELDS)
    if creating:
        audit.record("create", etype, eng.id, module=f"{etype}s", new={**after, "code": eng.code}, actor=actor)
    else:
        old, new = audit.changes(before, after)
        if new:
            audit.record("update", etype, eng.id, module=f"{etype}s", old=old, new=new, actor=actor)
    return eng


def set_archived(eng: Engagement, archived: bool, actor) -> None:
    eng.archived_at = datetime.now(timezone.utc) if archived else None
    eng.updated_by = actor.id
    audit.record("archive" if archived else "restore", eng.type, eng.id, module=f"{eng.type}s", actor=actor)


def financials(eng_id: uuid.UUID) -> dict:
    row = db.session.execute(text("SELECT * FROM v_engagement_financials WHERE engagement_id = :i"),
                             {"i": eng_id}).mappings().first()
    return dict(row) if row else {}


# ------------------------------------------------------------------ payment phases

def _phases_total(eng_id, exclude_id=None) -> Decimal:
    stmt = select(func.coalesce(func.sum(PaymentPhase.expected_amount), 0)).where(PaymentPhase.engagement_id == eng_id)
    if exclude_id:
        stmt = stmt.where(PaymentPhase.id != exclude_id)
    return db.session.scalar(stmt) or Decimal("0")


def phases(eng_id: uuid.UUID) -> list[dict]:
    return [dict(r) for r in db.session.execute(
        text("SELECT * FROM v_payment_phase_status WHERE engagement_id = :i ORDER BY seq"), {"i": eng_id}).mappings()]


def save_phase(eng: Engagement, phase: PaymentPhase | None, data: dict, actor) -> PaymentPhase:
    amount = _money(data.get("expected_amount"))
    if amount <= 0:
        raise EngagementError("Expected amount must be greater than zero.")
    sec = section_of(eng.id, data.get("section_id"))
    others = _phases_total(eng.id, phase.id if phase else None)
    if eng.contract_value and others + amount > eng.contract_value:
        raise EngagementError(f"Phases would total ₹{others + amount:,.2f}, more than the contract value "
                              f"₹{eng.contract_value:,.2f}. Increase the contract value first.")
    if phase is not None:
        received = phase_received(phase.id)
        if amount < received:
            raise EngagementError(f"₹{received:,.2f} has already been received on this phase; "
                                  "the expected amount can't be lower.")
    creating = phase is None
    if creating:
        seq = (db.session.scalar(select(func.max(PaymentPhase.seq)).where(PaymentPhase.engagement_id == eng.id)) or 0) + 1
        phase = PaymentPhase(engagement_id=eng.id, seq=seq, created_by=actor.id)
        db.session.add(phase)
        before = {}
    else:
        before = audit.snapshot(phase, ["name", "expected_amount", "expected_date", "notes", "section_id"])
    phase.section_id = sec.id if sec else None
    phase.name = data["name"].strip()
    phase.expected_amount = amount
    phase.expected_date = data.get("expected_date")
    phase.notes = (data.get("notes") or "").strip() or None
    phase.updated_by = actor.id
    db.session.flush()
    after = audit.snapshot(phase, ["name", "expected_amount", "expected_date", "notes", "section_id"])
    old, new = ({}, after) if creating else audit.changes(before, after)
    if new:
        audit.record("add_phase" if creating else "update_phase", eng.type, eng.id, module=f"{eng.type}s",
                     old=old or None, new=new, actor=actor, refs={"phase_id": phase.id})
    return phase


def delete_phase(eng: Engagement, phase: PaymentPhase, actor) -> None:
    used = db.session.scalar(select(func.count()).select_from(ReceiptAllocation)
                             .where(ReceiptAllocation.payment_phase_id == phase.id))
    if used:
        raise EngagementError("Payments are recorded against this phase, so it can't be deleted. "
                              "Reverse the receipts first or lower the expected amount.")
    audit.record("delete_phase", eng.type, eng.id, module=f"{eng.type}s", actor=actor,
                 old={"name": phase.name, "expected_amount": phase.expected_amount})
    db.session.delete(phase)


def upcoming_payments(etype: str | None = None, days: int = 30) -> list[dict]:
    sql = """SELECT p.id, p.name, p.expected_date, p.balance, p.payment_status, e.id AS engagement_id, e.type,
                    e.code, e.title
             FROM v_payment_phase_status p JOIN engagements e ON e.id = p.engagement_id
             WHERE p.balance > 0 AND NOT p.is_cancelled AND e.deleted_at IS NULL AND e.archived_at IS NULL
               AND e.status <> 'cancelled' AND p.expected_date IS NOT NULL AND p.expected_date <= :until
               {type_filter}
             ORDER BY p.expected_date LIMIT 10"""
    params = {"until": today_ist() + timedelta(days=days)}
    if etype:
        params["t"] = etype
    return [dict(r) for r in db.session.execute(
        text(sql.format(type_filter="AND e.type = :t" if etype else "")), params).mappings()]


# ------------------------------------------------------------------ workshop sections

def sections(eng_id) -> list[WorkshopSection]:
    return db.session.scalars(select(WorkshopSection).where(WorkshopSection.engagement_id == eng_id,
                                                            WorkshopSection.deleted_at.is_(None))
                              .order_by(WorkshopSection.sort_order, WorkshopSection.created_at)).all()


def section_totals(eng_id) -> dict:
    rows = sections(eng_id)
    return {"count": len(rows), "students": sum(s.student_count or 0 for s in rows),
            "budget": sum((s.budget or Decimal("0")) for s in rows)}


def save_section(eng: Engagement, section: WorkshopSection | None, data: dict, actor) -> WorkshopSection:
    if eng.type not in SECTION_TYPES:
        raise EngagementError("Sections / centres belong to workshops and programs.")
    students = int(data.get("student_count") or 0)
    psc = _money(data["per_student_cost"]) if data.get("per_student_cost") not in (None, "") else None
    budget = _money(data.get("budget")) if data.get("budget") not in (None, "") else None
    if budget is None or budget == 0:
        budget = (psc or Decimal("0")) * students
    if data.get("start_date") and data.get("end_date") and data["end_date"] < data["start_date"]:
        raise EngagementError("Section end date is before its start date.")
    followed = _contract_follows_sections(eng)
    creating = section is None
    if creating:
        order = (db.session.scalar(select(func.max(WorkshopSection.sort_order))
                                   .where(WorkshopSection.engagement_id == eng.id)) or 0) + 1
        section = WorkshopSection(engagement_id=eng.id, sort_order=order, created_by=actor.id)
        db.session.add(section)
        before = {}
    else:
        before = audit.snapshot(section, SECTION_FIELDS)
    old_trainer = None if creating else section.trainer_id
    for k in SECTION_FIELDS:
        if k in data:
            v = data[k]
            setattr(section, k, (v.strip() or None) if isinstance(v, str) else v)
    section.trainer_id = _uuid(data.get("trainer_id"))
    section.student_count, section.per_student_cost, section.budget = students, psc, budget
    section.updated_by = actor.id
    db.session.flush()
    if "skill_ids" in data:
        db.session.execute(WorkshopSectionSkill.__table__.delete().where(WorkshopSectionSkill.section_id == section.id))
        for sid in data["skill_ids"] or []:
            db.session.add(WorkshopSectionSkill(section_id=section.id, skill_id=_uuid(sid)))
    _sync_participants(eng)
    if followed:
        _follow_sections(eng, actor)
    _sync_section_trainer(eng, section, old_trainer, data.get("trainer_fee"), actor)
    after = audit.snapshot(section, SECTION_FIELDS)
    old, new = ({}, after) if creating else audit.changes(before, after)
    if new:
        audit.record("add_section" if creating else "update_section", eng.type, eng.id, module=f"{eng.type}s",
                     old=old or None, new=new, actor=actor, refs={"section_id": section.id, "section": section.title})
    return section


def section_member(eng_id, emp_id, section_id) -> EngagementMember | None:
    return db.session.scalar(select(EngagementMember).where(
        EngagementMember.engagement_id == eng_id, EngagementMember.employee_id == emp_id,
        EngagementMember.section_id == section_id, EngagementMember.removed_at.is_(None)))


def _sync_section_trainer(eng: Engagement, section: WorkshopSection, old_trainer, fee, actor) -> None:
    """The section's / centre's trainer is on its team, so their salary and fee count against it.

    Changing the trainer closes the previous trainer's assignment today (their months so far still count there);
    if the section hadn't started, the previous assignment is simply removed."""
    new = section.trainer_id
    fee = _money(fee) if fee not in (None, "") else None
    today = today_ist()
    started = section.start_date is not None and section.start_date < today
    if old_trainer and old_trainer != new:
        old = section_member(eng.id, old_trainer, section.id)
        if old is not None and old.role == "trainer":
            if started:
                old.assigned_to = today - timedelta(days=1)
                old.removed_at = datetime.now(timezone.utc) if old.assigned_from and old.assigned_from >= today else None
            else:
                old.removed_at = datetime.now(timezone.utc)
            audit.record("end_assignment", eng.type, eng.id, module=f"{eng.type}s", actor=actor,
                         old={"employee_id": old_trainer, "section": section.title},
                         refs={"member_id": old.id, "section_id": section.id})
    if new is None:
        return
    m = section_member(eng.id, new, section.id)
    if m is None:
        m = EngagementMember(engagement_id=eng.id, employee_id=new, section_id=section.id, role="trainer",
                             agreed_fee=fee, assigned_from=today if (old_trainer and started) else None,
                             created_by=actor.id)
        db.session.add(m)
        db.session.flush()
        audit.record("add_member", eng.type, eng.id, module=f"{eng.type}s", actor=actor,
                     new={"employee_id": new, "role": "trainer", "section": section.title, "agreed_fee": fee},
                     refs={"member_id": m.id, "section_id": section.id})
        send_assignment(eng, m, actor, section=section)
    else:
        m.assigned_to = None
        if fee is not None and fee != m.agreed_fee:
            audit.record("update_member", eng.type, eng.id, module=f"{eng.type}s", actor=actor,
                         old={"agreed_fee": m.agreed_fee}, new={"agreed_fee": fee}, refs={"member_id": m.id})
            m.agreed_fee = fee


def _contract_follows_sections(eng: Engagement) -> bool:
    """The contract value is 'made of' the sections when it is 0 or equals their total right now."""
    return not eng.contract_value or eng.contract_value == section_totals(eng.id)["budget"]


def _follow_sections(eng: Engagement, actor) -> None:
    """Keep the contract value equal to the sections total (skipped quietly if money already received / phased
    would make that impossible — the Sections tab then shows the difference)."""
    total = section_totals(eng.id)["budget"]
    if total == eng.contract_value:
        return
    try:
        sync_contract_to_sections(eng, actor)
    except EngagementError:
        pass


def remove_section(eng: Engagement, section: WorkshopSection, actor) -> None:
    followed = _contract_follows_sections(eng)
    section.deleted_at = datetime.now(timezone.utc)
    db.session.flush()
    _sync_participants(eng)
    if followed:
        _follow_sections(eng, actor)
    audit.record("remove_section", eng.type, eng.id, module=f"{eng.type}s", actor=actor,
                 refs={"section_id": section.id, "section": section.title})


def _sync_participants(eng: Engagement) -> None:
    totals = section_totals(eng.id)
    if totals["count"]:
        eng.participant_count = totals["students"]


def sync_contract_to_sections(eng: Engagement, actor) -> None:
    total = section_totals(eng.id)["budget"]
    received = engagement_received(eng.id)
    if total < received:
        raise EngagementError(f"Sections total ₹{total:,.2f} is less than the ₹{received:,.2f} already received.")
    if total < _phases_total(eng.id):
        raise EngagementError("Payment phases add up to more than the sections total. Adjust the phases first.")
    old = eng.contract_value
    eng.contract_value = total
    audit.record("update", eng.type, eng.id, module=f"{eng.type}s", actor=actor,
                 old={"contract_value": old}, new={"contract_value": total}, reason="Set to sections total")


# ------------------------------------------------------------------ team & progress

def add_member(eng: Engagement, data: dict, actor) -> EngagementMember:
    emp_id = _uuid(data.get("employee_id"))
    if emp_id is None:
        raise EngagementError("Choose a team member.")
    section_id = _uuid(data.get("section_id"))
    exists = db.session.scalar(select(EngagementMember.id).where(
        EngagementMember.engagement_id == eng.id, EngagementMember.employee_id == emp_id,
        EngagementMember.section_id.is_(None) if section_id is None else EngagementMember.section_id == section_id,
        EngagementMember.removed_at.is_(None)))
    if exists:
        raise EngagementError("This person is already on the team" + (" for that section." if section_id else "."))
    m = EngagementMember(engagement_id=eng.id, employee_id=emp_id, section_id=section_id, role=data["role"],
                         responsibilities=(data.get("responsibilities") or "").strip() or None,
                         agreed_fee=_money(data["agreed_fee"]) if data.get("agreed_fee") not in (None, "") else None,
                         created_by=actor.id)
    db.session.add(m)
    db.session.flush()
    audit.record("add_member", eng.type, eng.id, module=f"{eng.type}s", actor=actor,
                 new={"employee_id": emp_id, "role": m.role}, refs={"member_id": m.id})
    send_assignment(eng, m, actor, section=db.session.get(WorkshopSection, section_id) if section_id else None)
    return m


TYPE_LABEL = {"project": "project", "workshop": "workshop", "program": "program", "event": "event"}


def send_assignment(eng: Engagement, member: EngagementMember, actor, section: WorkshopSection | None = None):
    """Tell the person they've been added (in-app + email under Settings → Automatic emails → assignments).
    Never includes the fee — emails carry no pay data."""
    from flask import url_for
    from app.models import Employee
    from app.services import outbox
    from app.services.notify import notify
    from app.utils.dates import duration_label
    from app.utils.params import absolute_url
    emp = db.session.get(Employee, member.employee_id)
    if emp is None:
        return None
    what = TYPE_LABEL.get(eng.type, "engagement")
    role = {"trainer": "trainer", "coordinator": "coordinator", "manager": "manager"}.get(member.role, "team member")
    where = f" — {section.title}" if section is not None else ""
    title = f"You're assigned as {role}: {eng.title}{where}"
    if emp.user_id:
        notify([emp.user_id], "assignment", title, f"{eng.code}", link=url_for("me.work_details"), entity_type=eng.type,
               entity_id=eng.id, email=False)
    if not emp.email or emp.email.endswith("fynity.invalid"):
        return None
    start = (section.start_date if section is not None and section.start_date else eng.start_date)
    end = (section.end_date if section is not None and section.end_date else eng.end_date)
    client = db.session.get(Client, eng.client_id) if eng.client_id else None
    facts = [(what.capitalize(), f"{eng.title} ({eng.code})")]
    if section is not None:
        facts.append(("Section" if eng.type == "workshop" else "Centre / section", section.title))
        if section.student_count:
            facts.append(("Students", str(section.student_count)))
    if client is not None:
        facts.append(("Client", client.name))
    if start:
        facts.append(("Dates", f"{start:%d %b %Y}" + (f" to {end:%d %b %Y} ({duration_label(start, end)})" if end else "")))
    loc = (section.location if section is not None and section.location else None) or eng.location
    if loc:
        facts.append(("Location", loc))
    mode = (section.delivery_mode if section is not None and section.delivery_mode else None) or eng.delivery_mode
    if mode:
        facts.append(("Mode", mode.capitalize()))
    if member.responsibilities:
        facts.append(("Responsibilities", member.responsibilities))
    first = emp.full_name.split()[0] if emp.full_name else "there"
    message = (f"Dear {first},\n\nYou have been assigned as the {role} for the {what} “{eng.title}”{where}. "
               "The details are below.\n\nYou can see your assignments, dates and payments any time in the "
               "Fynity Portal under “My work & payments”. If anything here doesn't suit you, please reply to this "
               "email as soon as possible.")
    return outbox.send(to=emp.email, subject=f"New assignment: {eng.title}{where}", message=message,
                       kind="assignment", trigger="auto", category="trainer_assignment", facts=facts,
                       actor=actor, employee_id=emp.id, engagement_id=eng.id,
                       button=("Open my work", absolute_url("me.work_details")) if emp.user_id else None)


def remove_member(eng: Engagement, member: EngagementMember, actor) -> None:
    member.removed_at = datetime.now(timezone.utc)
    audit.record("remove_member", eng.type, eng.id, module=f"{eng.type}s", actor=actor,
                 old={"employee_id": member.employee_id, "role": member.role})


def add_update(eng: Engagement, data: dict, actor) -> EngagementUpdate:
    u = EngagementUpdate(engagement_id=eng.id, progress_pct=data.get("progress_pct"),
                         stage=(data.get("stage") or "").strip() or None, description=data["description"].strip(),
                         update_date=data.get("update_date") or today_ist(), created_by=actor.id)
    db.session.add(u)
    old = {"progress_pct": eng.progress_pct, "current_stage": eng.current_stage}
    if u.progress_pct is not None:
        eng.progress_pct = u.progress_pct
    if u.stage:
        eng.current_stage = u.stage
    if eng.progress_pct == 100 and eng.status == "active":
        eng.status = "completed"
        eng.actual_end_date = eng.actual_end_date or u.update_date
    db.session.flush()
    audit.record("progress_update", eng.type, eng.id, module=f"{eng.type}s", actor=actor, old=old,
                 new={"progress_pct": eng.progress_pct, "current_stage": eng.current_stage})
    return u


# ------------------------------------------------------------------ dashboards

def dashboard(etype: str | None) -> dict:
    where = "e.deleted_at IS NULL AND e.archived_at IS NULL" + (" AND e.type = :t" if etype else "")
    params = {"t": etype} if etype else {}
    counts = dict(db.session.execute(text(f"SELECT e.status, count(*) FROM engagements e WHERE {where} GROUP BY 1"),
                                     params).all())
    money = db.session.execute(text(f"""
        SELECT coalesce(sum(f.contract_value),0) contract, coalesce(sum(f.cash_received),0) received,
               coalesce(sum(greatest(f.pending,0)) FILTER (WHERE e.status <> 'cancelled'),0) pending,
               coalesce(sum(f.expenses),0) expenses, coalesce(sum(e.participant_count),0) participants,
               count(DISTINCT e.client_id) clients
        FROM engagements e JOIN v_engagement_financials f ON f.engagement_id = e.id WHERE {where}"""),
        params).mappings().one()
    return {"counts": counts, "total": sum(counts.values()), **dict(money)}
