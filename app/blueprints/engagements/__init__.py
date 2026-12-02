"""One blueprint, registered four times: /projects, /workshops, /programs, /events (url_defaults sets `etype`)."""
from __future__ import annotations

import uuid

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import or_, select, text
from sqlalchemy.exc import IntegrityError

from app.blueprints.auth.forms import EmptyForm
from app.blueprints.engagements.forms import (EngagementForm, MemberForm, PhaseForm, ReasonForm, ReceiveForm,
                                              SectionForm, UpdateForm, employee_choices, section_choices)
from app.extensions import db
from app.models import (ActivityLog, Client, ClientContact, Employee, EngagementMember, EngagementUpdate,
                        PaymentPhase, Receipt, User, WorkshopDetails, WorkshopSection, WorkshopSectionSkill)
from app.models import Engagement
from app.security.decorators import require_admin
from app.services import engagements as svc
from app.services import receipts as rsvc
from app.services.storage import DOCUMENT_TYPES, StorageError, save_upload
from app.utils.dates import today_ist

bp = Blueprint("engagements", __name__)
bp.before_request(require_admin)


def ep(name: str) -> str:
    return f"{request.blueprint}.{name}"


def _meta(etype: str) -> dict:
    return svc.TYPES[etype]


def _eng_or_404(eng_id, etype) -> Engagement:
    eng = svc.get(eng_id, etype)
    if eng is None:
        abort(404)
    return eng


@bp.context_processor
def _ctx():
    return {"ep": ep}


# ------------------------------------------------------------------ list + dashboard

@bp.get("/")
def index(etype: str):
    q = (request.args.get("q") or "").strip()
    status = request.args.get("status") or ""
    pay = request.args.get("pay") or ""
    show = request.args.get("show") if request.args.get("show") in ("current", "archived", "all") else "current"
    category = request.args.get("category") or ""
    from app.utils.params import as_uuid
    client = as_uuid(request.args.get("client"))

    where = ["e.type = :t", "e.deleted_at IS NULL"]
    params: dict = {"t": etype}
    if show == "current":
        where.append("e.archived_at IS NULL")
    elif show == "archived":
        where.append("e.archived_at IS NOT NULL")
    if category:
        where.append("e.category = :cat"); params["cat"] = category
    if client:
        where.append("e.client_id = :cl"); params["cl"] = client
    if status:
        where.append("e.status = :s"); params["s"] = status
    if q:
        where.append("(e.title ILIKE :q OR e.code ILIKE :q OR c.name ILIKE :q OR e.location ILIKE :q)")
        params["q"] = f"%{q}%"
    if pay == "unpaid":
        where.append("f.cash_received = 0 AND f.contract_value > 0")
    elif pay == "partial":
        where.append("f.cash_received > 0 AND f.pending > 0")
    elif pay == "paid":
        where.append("f.contract_value > 0 AND f.pending <= 0")
    rows = db.session.execute(text(f"""
        SELECT e.id, e.code, e.title, e.status, e.start_date, e.end_date, e.progress_pct, e.participant_count,
               e.delivery_mode, c.name AS client_name, f.contract_value, f.cash_received, f.pending
        FROM engagements e
        JOIN v_engagement_financials f ON f.engagement_id = e.id
        LEFT JOIN clients c ON c.id = e.client_id
        WHERE {' AND '.join(where)}
        ORDER BY (e.status IN ('completed','cancelled')), e.start_date DESC NULLS LAST, e.created_at DESC
        LIMIT 200"""), params).mappings().all()
    return render_template("engagements/index.html", rows=rows, meta=_meta(etype), etype=etype,
                           dash=svc.dashboard(etype), upcoming=svc.upcoming_payments(etype),
                           statuses=svc.STATUSES, f={"q": q, "status": status, "pay": pay, "show": show,
                                                     "category": category, "client": str(client or "")},
                           categories=[c for c in db.session.execute(text(
                               "SELECT DISTINCT category FROM engagements WHERE type = :t AND category IS NOT NULL "
                               "AND deleted_at IS NULL ORDER BY 1"), {"t": etype}).scalars()],
                           clients=db.session.execute(text(
                               "SELECT DISTINCT c.id, c.name FROM clients c JOIN engagements e ON e.client_id = c.id "
                               "WHERE e.type = :t AND e.deleted_at IS NULL ORDER BY c.name"), {"t": etype}).all())


# ------------------------------------------------------------------ create / edit

@bp.route("/new", methods=["GET", "POST"])
@bp.route("/<uuid:eng_id>/edit", methods=["GET", "POST"])
def form(etype: str, eng_id: uuid.UUID | None = None):
    eng = _eng_or_404(eng_id, etype) if eng_id else None
    form = EngagementForm(obj=eng).load_choices()
    if request.method == "GET":
        if eng is not None:
            for f in ("client_id", "primary_contact_id", "coordinator_id", "tax_rate_id"):
                getattr(form, f).data = str(getattr(eng, f) or "")
            wd = db.session.get(WorkshopDetails, eng.id) if etype == "workshop" else None
            form.per_student_cost.data = wd.per_student_cost if wd else None
        elif request.args.get("client_id"):
            form.client_id.data = request.args["client_id"]
    if form.validate_on_submit():
        try:
            saved = svc.save(eng, etype, form.data, current_user)
        except svc.EngagementError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(f"Saved {saved.code} — {saved.title}.", "success")
            return redirect(url_for(ep("detail"), eng_id=saved.id))
    return render_template("engagements/form.html", form=form, eng=eng, meta=_meta(etype), etype=etype)


@bp.post("/<uuid:eng_id>/archive")
def archive(etype: str, eng_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    eng = _eng_or_404(eng_id, etype)
    svc.set_archived(eng, eng.archived_at is None, current_user)
    db.session.commit()
    flash(f"{eng.code} {'archived' if eng.archived_at else 'restored'}.", "success")
    return redirect(url_for(ep("detail"), eng_id=eng.id))


# ------------------------------------------------------------------ detail

TABS = ["overview", "profit", "payments", "sections", "team", "agreement", "updates", "history"]


@bp.get("/<uuid:eng_id>")
def detail(etype: str, eng_id: uuid.UUID):
    eng = _eng_or_404(eng_id, etype)
    tab = request.args.get("tab") or "overview"
    if tab not in TABS or (tab == "sections" and etype not in svc.SECTION_TYPES):
        tab = "overview"
    ctx = dict(eng=eng, meta=_meta(etype), etype=etype, tab=tab, empty=EmptyForm(),
               fin=svc.financials(eng.id), phases=svc.phases(eng.id),
               client=db.session.get(Client, eng.client_id) if eng.client_id else None,
               contact=db.session.get(ClientContact, eng.primary_contact_id) if eng.primary_contact_id else None,
               coordinator=db.session.get(Employee, eng.coordinator_id) if eng.coordinator_id else None,
               workshop=db.session.get(WorkshopDetails, eng.id) if etype == "workshop" else None,
               sections=svc.sections(eng.id) if etype in svc.SECTION_TYPES else [],
               totals=svc.section_totals(eng.id) if etype in svc.SECTION_TYPES else None,
               unit="Centre" if etype == "program" else "Section")
    if tab == "overview" and ctx["client"] is not None:
        ctx["client_summary"] = db.session.execute(text("""
            SELECT count(*) AS n, count(*) FILTER (WHERE e.status IN ('upcoming', 'active')) AS live,
                   coalesce(sum(f.contract_value), 0) AS contract, coalesce(sum(f.invoiced), 0) AS invoiced,
                   coalesce(sum(f.cash_received), 0) AS received, coalesce(sum(greatest(f.pending, 0)), 0) AS pending,
                   min(e.start_date) AS since
            FROM engagements e JOIN v_engagement_financials f ON f.engagement_id = e.id
            WHERE e.client_id = :c AND e.deleted_at IS NULL"""), {"c": eng.client_id}).mappings().one()
        ctx["client_contacts"] = db.session.scalars(select(ClientContact).where(
            ClientContact.client_id == eng.client_id, ClientContact.deleted_at.is_(None))
            .order_by(ClientContact.is_primary.desc(), ClientContact.name).limit(3)).all()
    from app.services import agreements as agsvc
    ctx["agreement"] = agsvc.get("engagement", eng.id)
    ctx["agreement_eff"] = agsvc.effective_status(ctx["agreement"])
    ctx["agreement_expiring"] = agsvc.expiring_soon(ctx["agreement"])
    if tab == "agreement":
        ctx["agreement_docs"] = agsvc.documents("engagement", eng.id)
    if tab in ("overview", "payments", "sections"):
        ctx["invoices"] = db.session.execute(text("""
            SELECT i.id, i.invoice_no, i.status, i.invoice_date, i.total_amount, i.payment_phase_id, i.section_id,
                   i.layout, s.title AS section_title, p.name AS phase_name,
                   b.amount_received, b.balance_due, b.is_overdue
            FROM invoices i JOIN v_invoice_balance b ON b.id = i.id
            LEFT JOIN workshop_sections s ON s.id = i.section_id LEFT JOIN payment_phases p ON p.id = i.payment_phase_id
            WHERE i.engagement_id = :e ORDER BY (i.section_id IS NULL), s.sort_order, i.invoice_date DESC,
                  i.created_at DESC"""), {"e": eng.id}).mappings().all()
        ctx["section_invoice"] = {r.section_id: r for r in ctx["invoices"]
                                  if r.section_id and r.status != "cancelled"}
        ctx["phase_invoice"] = {r.payment_phase_id: r for r in ctx["invoices"]
                                if r.payment_phase_id and r.status != "cancelled"}
    if tab in ("overview", "profit"):
        from app.services import centres
        ctx["money"] = centres.summary(eng)
    if tab == "profit":
        ctx["expenses"] = db.session.execute(text("""
            SELECT x.id, x.expense_no, x.expense_date, x.description, x.amount, x.paid_source, x.claim_status,
                   c.name AS category_name, s.title AS section_title, p.full_name AS payee
            FROM expenses x JOIN finance_categories c ON c.id = x.category_id
            LEFT JOIN workshop_sections s ON s.id = x.section_id LEFT JOIN employees p ON p.id = x.payee_employee_id
            WHERE x.engagement_id = :e AND x.status = 'active' ORDER BY x.expense_date DESC"""), {"e": eng.id}).mappings().all()
    if tab == "overview":
        from datetime import datetime as _dt, timezone as _tz
        from app.blueprints.calendar import meetings_for
        ctx["meetings"] = meetings_for(engagement_id=eng.id)
        ctx["now"] = _dt.now(_tz.utc)
        ctx["interactions"] = db.session.execute(text("""
            SELECT i.kind, i.occurred_at, i.summary, i.next_follow_up, cc.name AS contact_name
            FROM client_interactions i LEFT JOIN client_contacts cc ON cc.id = i.contact_id
            WHERE i.engagement_id = :e ORDER BY i.occurred_at DESC LIMIT 20"""), {"e": eng.id}).mappings().all()
        ctx["expenses"] = db.session.execute(text("""
            SELECT x.id, x.expense_no, x.expense_date, x.description, x.amount, x.paid_source, x.claim_status,
                   c.name AS category_name FROM expenses x JOIN finance_categories c ON c.id = x.category_id
            WHERE x.engagement_id = :e AND x.status = 'active' ORDER BY x.expense_date DESC"""), {"e": eng.id}).mappings().all()
    if tab == "payments":
        ctx["phase_form"] = PhaseForm(prefix="ph")
        ctx["phase_form"].section_id.choices = section_choices(eng.id)
        ctx["section_names"] = {s.id: s.title for s in ctx["sections"]}
        ctx["phase_section"] = dict(db.session.execute(select(PaymentPhase.id, PaymentPhase.section_id)
                                                       .where(PaymentPhase.engagement_id == eng.id)).all())
        ctx["receipts"] = db.session.execute(text("""
            SELECT r.*, p.name AS phase_name, b.name AS bank_name, t.txn_no
            FROM receipts r
            LEFT JOIN receipt_allocations a ON a.receipt_id = r.id
            LEFT JOIN payment_phases p ON p.id = a.payment_phase_id
            LEFT JOIN bank_accounts b ON b.id = r.bank_account_id
            LEFT JOIN transactions t ON t.source_type = 'receipt' AND t.source_id = r.id
            WHERE r.engagement_id = :e ORDER BY r.received_date DESC, r.created_at DESC"""),
            {"e": eng.id}).mappings().all()
        ctx["reason_form"] = ReasonForm()
    if tab == "sections":
        from app.services import centres
        ctx["money"] = centres.summary(eng)
        ctx["team_by_section"] = {}
        for sid, name in db.session.execute(text(
                "SELECT m.section_id, e.full_name FROM engagement_members m JOIN employees e ON e.id = m.employee_id "
                "WHERE m.engagement_id = :e AND m.removed_at IS NULL AND m.section_id IS NOT NULL ORDER BY e.full_name"),
                {"e": eng.id}):
            ctx["team_by_section"].setdefault(sid, []).append(name)
        ctx["emp_names"] = dict(db.session.execute(select(Employee.id, Employee.full_name)).all())
        ctx["section_skills"] = {}
        for sid, name in db.session.execute(text(
                "SELECT ss.section_id, s.name FROM workshop_section_skills ss JOIN skills s ON s.id = ss.skill_id "
                "JOIN workshop_sections w ON w.id = ss.section_id WHERE w.engagement_id = :e ORDER BY s.name"),
                {"e": eng.id}):
            ctx["section_skills"].setdefault(sid, []).append(name)
    if tab == "team":
        mf = MemberForm(prefix="m")
        mf.employee_id.choices = employee_choices("— Choose —")
        mf.section_id.choices = section_choices(eng.id)
        ctx["member_form"] = mf
        ctx["members"] = db.session.execute(text("""
            SELECT m.*, e.full_name, e.designation, e.employee_type, s.title AS section_title
            FROM engagement_members m JOIN employees e ON e.id = m.employee_id
            LEFT JOIN workshop_sections s ON s.id = m.section_id
            WHERE m.engagement_id = :e AND m.removed_at IS NULL ORDER BY m.role, e.full_name"""),
            {"e": eng.id}).mappings().all()
    if tab == "updates":
        uf = UpdateForm(prefix="u")
        uf.progress_pct.data, uf.stage.data, uf.update_date.data = eng.progress_pct, eng.current_stage, today_ist()
        ctx["update_form"] = uf
        ctx["updates"] = db.session.scalars(select(EngagementUpdate).where(EngagementUpdate.engagement_id == eng.id)
                                            .order_by(EngagementUpdate.update_date.desc(),
                                                      EngagementUpdate.created_at.desc())).all()
    if tab in ("updates", "history", "overview"):
        ctx["user_names"] = dict(db.session.execute(select(User.id, User.full_name)).all())
    if tab == "history":
        from app.services import outbox
        ctx["mails"] = outbox.history(engagement_id=eng.id)
        ctx["history"] = db.session.scalars(select(ActivityLog).where(ActivityLog.entity_id == eng.id)
                                            .order_by(ActivityLog.occurred_at.desc()).limit(100)).all()
    return render_template("engagements/detail.html", **ctx)


def _back(eng, tab):
    return redirect(url_for(ep("detail"), eng_id=eng.id, tab=tab))


# ------------------------------------------------------------------ payment phases & receipts

@bp.post("/<uuid:eng_id>/phases")
@bp.route("/<uuid:eng_id>/phases/<uuid:phase_id>", methods=["GET", "POST"])
def phase_form(etype: str, eng_id: uuid.UUID, phase_id: uuid.UUID | None = None):
    eng = _eng_or_404(eng_id, etype)
    phase = None
    if phase_id:
        phase = db.session.get(PaymentPhase, phase_id)
        if phase is None or phase.engagement_id != eng.id:
            abort(404)
    form = PhaseForm(prefix="ph", obj=phase)
    form.section_id.choices = section_choices(eng.id)
    if request.method == "GET" and phase is not None:
        form.section_id.data = str(phase.section_id or "")
    if form.validate_on_submit():
        try:
            svc.save_phase(eng, phase, form.data, current_user)
        except svc.EngagementError as exc:
            db.session.rollback()
            flash(str(exc), "error")
            if phase is None:
                return _back(eng, "payments")
        else:
            db.session.commit()
            flash("Payment phase saved.", "success")
            return _back(eng, "payments")
    elif request.method == "POST":
        flash("Enter a phase name and an amount greater than zero.", "error")
        if phase is None:
            return _back(eng, "payments")
    return render_template("engagements/phase_form.html", form=form, eng=eng, phase=phase, meta=_meta(etype),
                           etype=etype, empty=EmptyForm())


@bp.post("/<uuid:eng_id>/phases/<uuid:phase_id>/delete")
def phase_delete(etype: str, eng_id: uuid.UUID, phase_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    eng = _eng_or_404(eng_id, etype)
    phase = db.session.get(PaymentPhase, phase_id)
    if phase is None or phase.engagement_id != eng.id:
        abort(404)
    try:
        svc.delete_phase(eng, phase, current_user)
    except svc.EngagementError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        db.session.commit()
        flash("Phase deleted.", "success")
    return _back(eng, "payments")


@bp.route("/<uuid:eng_id>/phases/<uuid:phase_id>/receive", methods=["GET", "POST"])
def receive(etype: str, eng_id: uuid.UUID, phase_id: uuid.UUID):
    """PRD §7.3 'Mark as Received'."""
    eng = _eng_or_404(eng_id, etype)
    phase = db.session.get(PaymentPhase, phase_id)
    if phase is None or phase.engagement_id != eng.id:
        abort(404)
    balance = phase.expected_amount - rsvc.phase_received(phase.id)
    form = ReceiveForm(prefix="r").load_choices()
    duplicate_of = None
    if request.method == "GET":
        form.amount.data = balance if balance > 0 else None
        form.received_date.data = today_ist()
        form.idempotency_key.data = uuid.uuid4().hex
        from app.models import BankAccount
        default_bank = db.session.scalar(select(BankAccount.id).where(BankAccount.show_on_invoice.is_(True)))
        if default_bank:
            form.bank_account_id.data = str(default_bank)
    if form.validate_on_submit():
        try:
            proof_id = None
            if form.proof.data and getattr(form.proof.data, "filename", ""):
                proof_id = save_upload(form.proof.data, allowed=DOCUMENT_TYPES, folder="payment-proofs",
                                       sensitivity="confidential", actor=current_user).id
            receipt, created = rsvc.record_phase_receipt(
                phase.id, amount=form.amount.data, received_date=form.received_date.data,
                bank_account_id=uuid.UUID(form.bank_account_id.data), payment_method=form.payment_method.data,
                reference_no=form.reference_no.data, description=form.description.data,
                idempotency_key=form.idempotency_key.data, proof_file_id=proof_id, actor=current_user,
                confirm_duplicate_reference=form.confirm_duplicate_reference.data)
        except rsvc.DuplicateReference as exc:
            db.session.rollback()
            duplicate_of = exc.existing
        except (rsvc.ReceiptError, StorageError, ValueError) as exc:
            db.session.rollback()
            flash(str(exc), "error")
        except IntegrityError:
            db.session.rollback()            # same form submitted twice at the same instant
            flash("This payment was already recorded.", "info")
            return _back(eng, "payments")
        else:
            db.session.commit()
            if created:
                flash(f"Recorded ₹{receipt.amount:,.2f} as {receipt.receipt_no}.", "success")
            else:
                flash(f"Already recorded as {receipt.receipt_no} — nothing was added twice.", "info")
            return _back(eng, "payments")
    return render_template("engagements/receive.html", form=form, eng=eng, phase=phase, balance=balance,
                           meta=_meta(etype), etype=etype, duplicate_of=duplicate_of)


@bp.post("/<uuid:eng_id>/receipts/<uuid:receipt_id>/reverse")
def reverse_receipt(etype: str, eng_id: uuid.UUID, receipt_id: uuid.UUID):
    eng = _eng_or_404(eng_id, etype)
    receipt = db.session.get(Receipt, receipt_id)
    if receipt is None or receipt.engagement_id != eng.id:
        abort(404)
    form = ReasonForm()
    if not form.validate_on_submit():
        flash("A reason is required to reverse a payment.", "error")
        return _back(eng, "payments")
    try:
        rsvc.reverse_receipt(receipt, form.reason.data, current_user)
    except Exception as exc:  # ReceiptError / LedgerError
        db.session.rollback()
        flash(str(exc), "error")
    else:
        db.session.commit()
        flash(f"{receipt.receipt_no} reversed. The ledger has a matching reversal entry.", "success")
    return _back(eng, "payments")


# ------------------------------------------------------------------ workshop sections

@bp.route("/<uuid:eng_id>/sections/new", methods=["GET", "POST"])
@bp.route("/<uuid:eng_id>/sections/<uuid:section_id>", methods=["GET", "POST"])
def section_form(etype: str, eng_id: uuid.UUID, section_id: uuid.UUID | None = None):
    if etype not in svc.SECTION_TYPES:
        abort(404)
    eng = _eng_or_404(eng_id, etype)
    section = None
    if section_id:
        section = db.session.get(WorkshopSection, section_id)
        if section is None or section.engagement_id != eng.id or section.deleted_at:
            abort(404)
    form = SectionForm(obj=section).load_choices()
    if request.method == "GET":
        if section:
            form.trainer_id.data = str(section.trainer_id or "")
            tm = svc.section_member(eng.id, section.trainer_id, section.id) if section.trainer_id else None
            form.trainer_fee.data = tm.agreed_fee if tm else None
            form.skill_ids.data = [str(s) for s in db.session.scalars(
                select(WorkshopSectionSkill.skill_id).where(WorkshopSectionSkill.section_id == section.id))]
        else:
            wd = db.session.get(WorkshopDetails, eng.id)
            form.per_student_cost.data = wd.per_student_cost if wd else None
            form.start_date.data, form.end_date.data = eng.start_date, eng.end_date
            form.delivery_mode.data = eng.delivery_mode or ""
            form.status.data = eng.status if eng.status in dict(svc.STATUSES) else "upcoming"
            form.budget.data = None
    if form.validate_on_submit():
        try:
            svc.save_section(eng, section, form.data, current_user)
        except svc.EngagementError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(("Centre" if etype == "program" else "Section") + " saved.", "success")
            return _back(eng, "sections")
    return render_template("engagements/section_form.html", form=form, eng=eng, section=section, meta=_meta(etype),
                           etype=etype, empty=EmptyForm(), unit="Centre" if etype == "program" else "Section")


@bp.post("/<uuid:eng_id>/sections/<uuid:section_id>/remove")
def section_remove(etype: str, eng_id: uuid.UUID, section_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    eng = _eng_or_404(eng_id, etype)
    section = db.session.get(WorkshopSection, section_id)
    if section is None or section.engagement_id != eng.id:
        abort(404)
    svc.remove_section(eng, section, current_user)
    db.session.commit()
    flash(f"Removed {'centre' if etype == 'program' else 'section'} {section.title}.", "success")
    return _back(eng, "sections")


@bp.post("/<uuid:eng_id>/sections/sync-contract")
def sync_contract(etype: str, eng_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    eng = _eng_or_404(eng_id, etype)
    try:
        svc.sync_contract_to_sections(eng, current_user)
    except svc.EngagementError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        db.session.commit()
        flash("Contract value updated to the sections total.", "success")
    return _back(eng, "sections")


# ------------------------------------------------------------------ team & progress

@bp.post("/<uuid:eng_id>/team")
def add_member(etype: str, eng_id: uuid.UUID):
    eng = _eng_or_404(eng_id, etype)
    form = MemberForm(prefix="m")
    form.employee_id.choices = employee_choices("— Choose —")
    form.section_id.choices = section_choices(eng.id)
    if form.validate_on_submit():
        try:
            svc.add_member(eng, form.data, current_user)
        except svc.EngagementError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Team member added.", "success")
    else:
        flash("Choose a person and role.", "error")
    return _back(eng, "team")


@bp.post("/<uuid:eng_id>/team/<uuid:member_id>/remove")
def remove_member(etype: str, eng_id: uuid.UUID, member_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    eng = _eng_or_404(eng_id, etype)
    m = db.session.get(EngagementMember, member_id)
    if m is None or m.engagement_id != eng.id:
        abort(404)
    svc.remove_member(eng, m, current_user)
    db.session.commit()
    flash("Removed from the team.", "success")
    return _back(eng, "team")


@bp.post("/<uuid:eng_id>/updates")
def add_update(etype: str, eng_id: uuid.UUID):
    eng = _eng_or_404(eng_id, etype)
    form = UpdateForm(prefix="u")
    if form.validate_on_submit():
        svc.add_update(eng, form.data, current_user)
        db.session.commit()
        flash("Progress updated.", "success")
    else:
        flash("Describe the update (progress must be 0–100).", "error")
    return _back(eng, "updates")
