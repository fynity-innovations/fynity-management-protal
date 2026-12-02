"""People → Employees: directory, registration links, applications, profiles, employment, documents. Admin-only."""
from __future__ import annotations

import uuid

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import func, or_, select, text

from app.blueprints.auth.forms import EmptyForm
from app.blueprints.employees.details import save_files, split
from app.blueprints.employees.forms import (DOC_CATEGORIES, RESTRICTED_DOCS, AdminEmployeeForm, ApproveForm,
                                            DocumentForm, EmploymentForm, InviteForm, PhotoForm, RejectForm)
from app.blueprints.engagements.forms import option_choices
from app.extensions import db
from app.models import (ActivityLog, Employee, EmployeeApplication, EmployeeBankAccount, EmployeeEducation,
                        EmployeeEmergencyContact, EmployeeIdentity, EmploymentHistory, File, FileLink,
                        RegistrationInvite, Skill, EmployeeSkill, User)
from app.security.decorators import require_admin
from app.services import people
from app.services.storage import DOCUMENT_TYPES, IMAGE_TYPES, StorageError, save_upload
from app.utils.dates import today_ist

bp = Blueprint("employees", __name__, url_prefix="/employees")
bp.before_request(require_admin)
TYPE_LABELS = dict(people.EMPLOYEE_TYPES) | {"founder": "Founder"}


def _emp_or_404(emp_id) -> Employee:
    e = db.session.get(Employee, emp_id)
    if e is None or e.deleted_at is not None:
        abort(404)
    return e


def _with_options(form):
    if hasattr(form, "designation"):
        form.designation.choices = option_choices("designation")
    if hasattr(form, "department"):
        form.department.choices = option_choices("department")
    return form


# ------------------------------------------------------------------ directory

@bp.get("/")
def index():
    f = {k: request.args.get(k) or "" for k in ("q", "type", "status", "designation", "show")}
    f["status"] = f["status"] or ("all" if f["show"] == "archived" else "active")
    f["show"] = f["show"] or "current"
    stmt = select(Employee).where(Employee.deleted_at.is_(None))
    if f["show"] == "current":
        stmt = stmt.where(Employee.archived_at.is_(None))
    elif f["show"] == "archived":
        stmt = stmt.where(Employee.archived_at.is_not(None))
    if f["status"] != "all":
        stmt = stmt.where(Employee.status == f["status"])
    if f["type"]:
        stmt = stmt.where(Employee.employee_type == f["type"])
    if f["designation"]:
        stmt = stmt.where(Employee.designation == f["designation"])
    if f["q"]:
        like = f"%{f['q']}%"
        stmt = stmt.where(or_(Employee.full_name.ilike(like), Employee.email.ilike(like),
                              Employee.employee_code.ilike(like), Employee.phone.ilike(like)))
    rows = db.session.scalars(stmt.order_by(Employee.full_name)).all()
    from app.services import exports
    if (fmt := exports.wanted()):
        return _export_employees(rows, fmt)
    assigned = dict(db.session.execute(text(
        "SELECT employee_id, count(DISTINCT engagement_id) FROM engagement_members WHERE removed_at IS NULL "
        "GROUP BY employee_id")).all())
    pending = db.session.scalar(select(func.count()).select_from(EmployeeApplication)
                                .where(EmployeeApplication.status == "pending_approval"))
    counts = dict(db.session.execute(select(Employee.employee_type, func.count()).where(
        Employee.deleted_at.is_(None), Employee.archived_at.is_(None), Employee.status == "active")
        .group_by(Employee.employee_type)).all())
    return render_template("employees/index.html", rows=rows, f=f, assigned=assigned, pending=pending,
                           counts=counts, types=TYPE_LABELS, designations=option_choices("designation")[1:])


def _export_employees(rows, fmt):
    """Every employee field for HR / income-tax work: PAN in full, Aadhaar and bank account masked."""
    from app.models import EmployeeBankAccount, EmployeeEmergencyContact, EmployeeIdentity
    from app.security.crypto import decrypt, mask_aadhaar, mask_account
    from app.services import exports
    ids = [e.id for e in rows]
    ident = {i.employee_id: i for i in db.session.scalars(select(EmployeeIdentity)
                                                         .where(EmployeeIdentity.employee_id.in_(ids)))} if ids else {}
    banks = {b.employee_id: b for b in db.session.scalars(select(EmployeeBankAccount).where(
        EmployeeBankAccount.employee_id.in_(ids), EmployeeBankAccount.deleted_at.is_(None),
        EmployeeBankAccount.is_primary.is_(True)))} if ids else {}
    emerg = {}
    for c in (db.session.scalars(select(EmployeeEmergencyContact).where(EmployeeEmergencyContact.employee_id.in_(ids)))
              if ids else []):
        emerg.setdefault(c.employee_id, c)
    salary = dict(db.session.execute(text("""
        SELECT s.employee_id, coalesce(sum(l.monthly_amount), 0) FROM (
            SELECT DISTINCT ON (employee_id) id, employee_id FROM salary_structures
            WHERE effective_from <= CURRENT_DATE ORDER BY employee_id, effective_from DESC) s
        JOIN salary_structure_lines l ON l.structure_id = s.id
        JOIN salary_components c ON c.code = l.component_code AND c.kind = 'earning'
        GROUP BY s.employee_id""")).all())
    skills = {}
    for emp_id, name in db.session.execute(text(
            "SELECT es.employee_id, s.name FROM employee_skills es JOIN skills s ON s.id = es.skill_id "
            "ORDER BY s.name")).all():
        skills.setdefault(emp_id, []).append(name)
    cols = [("Employee ID", "text"), ("Full name", "text"), ("Name as per PAN", "text"),
            ("Name as per Aadhaar", "text"), ("Type", "text"), ("Designation", "text"), ("Department", "text"),
            ("Employment type", "text"), ("Work location", "text"), ("Status", "text"), ("Joining date", "date"),
            ("Expected end date", "date"), ("Exit date", "date"), ("Exit reason", "text"), ("Email", "text"),
            ("Phone", "text"), ("Alternate phone", "text"), ("Date of birth", "date"), ("Gender", "text"),
            ("Blood group", "text"), ("Current address", "text"), ("Permanent address", "text"), ("PAN", "text"),
            ("Aadhaar", "text"), ("Bank", "text"), ("Branch", "text"), ("IFSC", "text"), ("Account no.", "text"),
            ("Account holder", "text"), ("Monthly gross salary", "money"), ("Experience (years)", "number"),
            ("Previous company", "text"), ("Previous role", "text"), ("Emergency contact", "text"),
            ("Emergency relation", "text"), ("Emergency phone", "text"), ("Skills", "text"), ("GitHub", "text"),
            ("LinkedIn", "text"), ("Portfolio", "text"), ("Portal login", "text"), ("Archived", "text")]
    out = []
    for e in rows:
        i, b, c = ident.get(e.id), banks.get(e.id), emerg.get(e.id)
        out.append([e.employee_code, e.full_name, e.name_as_pan, e.name_as_aadhaar, TYPE_LABELS.get(e.employee_type,
                    e.employee_type), e.designation, e.department, e.employment_type, e.work_location, e.status,
                    e.joining_date, e.expected_end_date, e.exit_date, e.exit_reason, e.email, e.phone, e.alt_phone,
                    e.date_of_birth, e.gender, e.blood_group, e.current_address, e.permanent_address,
                    decrypt(i.pan_enc) if i and i.pan_enc else None,
                    mask_aadhaar(i.aadhaar_last4) if i and i.aadhaar_last4 else None,
                    b.bank_name if b else None, b.branch if b else None, b.ifsc if b else None,
                    mask_account(b.account_last4) if b else None, b.account_holder if b else None,
                    salary.get(e.id), e.experience_years, e.previous_company, e.previous_role,
                    c.name if c else None, c.relationship if c else None, c.phone if c else None,
                    skills.get(e.id), e.github_url, e.linkedin_url, e.portfolio_url,
                    "Yes" if e.user_id else "No", "Yes" if e.archived_at else "No"])
    return exports.respond("employees", cols, out, fmt, actor=current_user, module="employees")


def _admin_form(emp: Employee | None = None) -> AdminEmployeeForm:
    form = _with_options(AdminEmployeeForm(data=people.employee_form_data(emp) if emp and request.method == "GET" else None))
    if emp is not None:
        # role / dates are changed from the Work tab (they keep an employment-history trail)
        for name in ("employee_type", "designation", "department", "employment_type", "work_location",
                     "joining_date", "expected_end_date", "create_login"):
            delattr(form, name)
    return form


@bp.route("/new", methods=["GET", "POST"])
def new():
    """Admins can add a trainer / employee with all their details themselves (no registration link needed)."""
    form = _admin_form()
    if request.method == "GET":
        form.joining_date.data = today_ist()
    if form.validate_on_submit():
        try:
            data, sens = split(form)
            emp = people.create_manual(data, current_user, sens)
            for category, f in save_files(form, folder="employees", actor=current_user):
                db.session.add(FileLink(file_id=f.id, entity_type="employee", entity_id=emp.id, category=category,
                                        created_by=current_user.id))
                if category == "photo":
                    emp.photo_file_id = f.id
        except (people.PeopleError, StorageError) as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(f"Added {emp.full_name} ({emp.employee_code}).", "success")
            return redirect(url_for("employees.profile", emp_id=emp.id))
    return render_template("employees/new.html", form=form, emp=None)


@bp.route("/<uuid:emp_id>/edit", methods=["GET", "POST"])
def edit(emp_id: uuid.UUID):
    """Admin edits the same details the person gave at registration (identity / bank: blank = keep)."""
    emp = _emp_or_404(emp_id)
    form = _admin_form(emp)
    del form.email
    if form.validate_on_submit():
        try:
            data, sens = split(form)
            people.update_details(emp, data, sens, current_user)
            for category, f in save_files(form, folder="employees", actor=current_user):
                if category == "photo":
                    people.set_photo(emp, f, current_user)
                else:
                    db.session.add(FileLink(file_id=f.id, entity_type="employee", entity_id=emp.id,
                                            category=category, created_by=current_user.id))
        except (people.PeopleError, StorageError) as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Details saved.", "success")
            return redirect(url_for("employees.profile", emp_id=emp.id, tab="personal"))
    has_account = bool(db.session.scalar(select(EmployeeBankAccount.id).where(
        EmployeeBankAccount.employee_id == emp.id, EmployeeBankAccount.deleted_at.is_(None))))
    return render_template("employees/new.html", form=form, emp=emp, has_account=has_account,
                           photo_url=url_for("files.employee_photo", emp_id=emp.id) if emp.photo_file_id else None)


@bp.post("/<uuid:emp_id>/archive")
def archive(emp_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    emp = _emp_or_404(emp_id)
    people.set_archived(emp, emp.archived_at is None, current_user)
    db.session.commit()
    flash(f"{emp.full_name} {'archived' if emp.archived_at else 'restored'}.", "success")
    return redirect(url_for("employees.profile", emp_id=emp.id))


@bp.post("/<uuid:emp_id>/photo")
def photo(emp_id: uuid.UUID):
    emp = _emp_or_404(emp_id)
    form = PhotoForm()
    up = form.photo.data if form.validate_on_submit() else None
    if not (up and getattr(up, "filename", "")):
        flash("Choose a photo to upload.", "error")
        return redirect(url_for("employees.profile", emp_id=emp.id))
    try:
        f = save_upload(up, allowed=IMAGE_TYPES, folder="employees", sensitivity="confidential", actor=current_user)
        people.set_photo(emp, f, current_user)
    except StorageError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        db.session.commit()
        flash("Profile photo updated.", "success")
    return redirect(url_for("employees.profile", emp_id=emp.id))


# ------------------------------------------------------------------ registration links

@bp.route("/invites", methods=["GET", "POST"])
def invites():
    from app.utils.params import absolute_url
    form = InviteForm()
    new_link = None
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        if db.session.scalar(select(Employee.id).where(func.lower(Employee.email) == email)):
            flash("Someone with this email is already in the portal.", "error")
        else:
            inv, raw = people.create_invite(None, current_user, email, 1, form.days.data or 7, full_name=form.full_name.data)
            new_link = absolute_url("onboarding.start", token=raw)
            log = people.send_invite_email(inv, new_link, current_user)
            db.session.commit()
            if log.status == "sent":
                flash(f"Registration link emailed to {form.full_name.data} ({email}).", "success")
            elif log.status == "skipped":
                flash("Link created. Invite emails are switched off (Settings → Automatic emails), so copy the "
                      "link below and share it.", "warning")
            else:
                flash(f"Link created, but the email could not be sent ({log.error}). Copy the link below and share it.",
                      "error")
            form = InviteForm(formdata=None)
    rows = db.session.scalars(select(RegistrationInvite).order_by(RegistrationInvite.created_at.desc()).limit(50)).all()
    names = dict(db.session.execute(select(User.id, User.full_name)).all())
    from datetime import datetime, timezone
    return render_template("employees/invites.html", form=form, rows=rows, new_link=new_link, names=names,
                           types=TYPE_LABELS, now=datetime.now(timezone.utc), empty=EmptyForm())


@bp.post("/invites/<uuid:invite_id>/revoke")
def revoke_invite(invite_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    inv = db.session.get(RegistrationInvite, invite_id) or abort(404)
    people.revoke_invite(inv, current_user)
    db.session.commit()
    flash("Link revoked.", "success")
    return redirect(url_for("employees.invites"))


# ------------------------------------------------------------------ applications

@bp.get("/applications")
def applications():
    status = request.args.get("status") or "pending_approval"
    rows = db.session.scalars(select(EmployeeApplication).where(EmployeeApplication.status == status)
                              .order_by(EmployeeApplication.submitted_at.desc().nullslast(),
                                        EmployeeApplication.created_at.desc())).all()
    return render_template("employees/applications.html", rows=rows, status=status)


@bp.route("/applications/<uuid:app_id>", methods=["GET", "POST"])
def application(app_id: uuid.UUID):
    app_ = db.session.get(EmployeeApplication, app_id) or abort(404)
    approve_form = _with_options(ApproveForm(prefix="ap"))
    reject_form = RejectForm(prefix="rj")
    if request.method == "GET":
        approve_form.joining_date.data = today_ist()
    action = request.form.get("action")
    if action == "approve" and approve_form.validate_on_submit():
        try:
            emp = people.approve(app_.id, current_user, employee_type=approve_form.employee_type.data,
                                 designation=approve_form.designation.data or None,
                                 department=approve_form.department.data or None,
                                 employment_type=approve_form.employment_type.data or None,
                                 joining_date=approve_form.joining_date.data,
                                 expected_end_date=approve_form.expected_end_date.data,
                                 work_location=approve_form.work_location.data or None,
                                 create_login=approve_form.create_login.data)
        except people.PeopleError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(f"Approved. {emp.full_name} is now {emp.employee_code}"
                  + (" and has been emailed a password set-up link." if emp.user_id else "."), "success")
            return redirect(url_for("employees.profile", emp_id=emp.id))
    elif action == "reject" and reject_form.validate_on_submit():
        try:
            people.reject(app_.id, reject_form.reason.data, current_user)
        except people.PeopleError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Application rejected.", "success")
            return redirect(url_for("employees.applications"))
    sens = people.application_sensitive(app_)
    from app.security.crypto import mask_aadhaar, mask_account, mask_pan
    masked = {"aadhaar": mask_aadhaar(sens.get("aadhaar")), "pan": mask_pan(sens.get("pan")) or "",
              "account": mask_account(sens.get("account_no")), "ifsc": sens.get("ifsc"),
              "bank": sens.get("bank_name"), "branch": sens.get("bank_branch"), "holder": sens.get("bank_holder")}
    files = db.session.execute(select(FileLink.category, File).join(File, File.id == FileLink.file_id).where(
        FileLink.entity_type == "employee_application", FileLink.entity_id == app_.id,
        FileLink.deleted_at.is_(None))).all()
    return render_template("employees/application.html", app_=app_, f=app_.form_data or {}, masked=masked,
                           files=files, approve_form=approve_form, reject_form=reject_form, types=TYPE_LABELS,
                           reviewer=db.session.get(User, app_.reviewed_by) if app_.reviewed_by else None)


# ------------------------------------------------------------------ profile

TABS = ["overview", "personal", "work", "agreement", "documents", "emails", "history"]


@bp.get("/<uuid:emp_id>")
def profile(emp_id: uuid.UUID):
    emp = _emp_or_404(emp_id)
    tab = request.args.get("tab") if request.args.get("tab") in TABS else "overview"
    ident = db.session.get(EmployeeIdentity, emp.id)
    bank = db.session.scalar(select(EmployeeBankAccount).where(EmployeeBankAccount.employee_id == emp.id,
                                                               EmployeeBankAccount.is_primary.is_(True),
                                                               EmployeeBankAccount.deleted_at.is_(None)))
    ctx = dict(emp=emp, tab=tab, ident=ident, bank=bank, types=TYPE_LABELS, empty=EmptyForm(), photo_form=PhotoForm(),
               user=db.session.get(User, emp.user_id) if emp.user_id else None,
               manager=db.session.get(Employee, emp.reporting_manager_id) if emp.reporting_manager_id else None,
               assignments=db.session.execute(text("""
                   SELECT m.role, m.agreed_fee, e.id, e.type, e.code, e.title, e.status, e.start_date, e.end_date,
                          s.title AS section_title
                   FROM engagement_members m JOIN engagements e ON e.id = m.engagement_id
                   LEFT JOIN workshop_sections s ON s.id = m.section_id
                   WHERE m.employee_id = :e AND m.removed_at IS NULL ORDER BY e.start_date DESC NULLS LAST"""),
                   {"e": emp.id}).mappings().all(),
               skills=db.session.execute(select(Skill.name, EmployeeSkill.kind).join(
                   EmployeeSkill, EmployeeSkill.skill_id == Skill.id).where(EmployeeSkill.employee_id == emp.id)
                   .order_by(Skill.name)).all(),
               revealed=request.args.get("revealed"))
    from app.services import agreements as agsvc
    ctx["agreement"] = agsvc.get("employee", emp.id)
    ctx["agreement_eff"] = agsvc.effective_status(ctx["agreement"])
    ctx["agreement_expiring"] = agsvc.expiring_soon(ctx["agreement"])
    if tab == "agreement":
        ctx["agreement_docs"] = agsvc.documents("employee", emp.id)
    if tab == "emails":
        from app.services import outbox
        ctx["mails"] = outbox.history(employee_id=emp.id)
    if tab == "overview":
        from app.services import selfservice, workdays
        ctx["pay"] = selfservice.pay_summary(emp)
        ctx["days_all"] = workdays.summary(emp.id, emp.joining_date, None)
    if tab == "personal":
        ctx["education"] = db.session.scalars(select(EmployeeEducation).where(EmployeeEducation.employee_id == emp.id)
                                              .order_by(EmployeeEducation.passing_year.desc().nullslast())).all()
        ctx["emergency"] = db.session.scalars(select(EmployeeEmergencyContact)
                                              .where(EmployeeEmergencyContact.employee_id == emp.id)).all()
    if tab == "work":
        ef = _with_options(EmploymentForm(obj=emp))
        ef.employee_type.data = emp.employee_type
        mgrs = db.session.scalars(select(Employee).where(Employee.id != emp.id, Employee.status == "active")
                                  .order_by(Employee.full_name)).all()
        ef.reporting_manager_id.choices = [("", "—")] + [(str(m.id), m.full_name) for m in mgrs]
        ef.reporting_manager_id.data = str(emp.reporting_manager_id or "")
        ef.effective_date.data = today_ist()
        ctx["emp_form"] = ef
        ctx["history"] = db.session.scalars(select(EmploymentHistory).where(EmploymentHistory.employee_id == emp.id)
                                            .order_by(EmploymentHistory.effective_date.desc(),
                                                      EmploymentHistory.created_at.desc())).all()
    if tab == "documents":
        ctx["doc_form"] = DocumentForm()
        ctx["docs"] = db.session.execute(select(FileLink, File).join(File, File.id == FileLink.file_id).where(
            FileLink.entity_type == "employee", FileLink.entity_id == emp.id, FileLink.deleted_at.is_(None))
            .order_by(FileLink.created_at.desc())).all()
        ctx["doc_labels"] = dict(DOC_CATEGORIES)
    if tab == "history":
        ctx["logs"] = db.session.scalars(select(ActivityLog).where(ActivityLog.entity_id == emp.id)
                                         .order_by(ActivityLog.occurred_at.desc()).limit(100)).all()
    return render_template("employees/profile.html", **ctx)


@bp.post("/<uuid:emp_id>/employment")
def employment(emp_id: uuid.UUID):
    emp = _emp_or_404(emp_id)
    form = _with_options(EmploymentForm())
    form.reporting_manager_id.choices = [("", "—")]
    if form.validate_on_submit():
        data = {k: getattr(form, k).data for k in ("employee_type", "designation", "department", "employment_type",
                                                   "work_location", "status", "exit_date", "exit_reason",
                                                   "expected_end_date")}
        if form.joining_date.data:
            data["joining_date"] = form.joining_date.data
        if data.get("employee_type") not in dict(people.EMPLOYEE_TYPES) | {"founder": 1}:
            data.pop("employee_type")
        rm = form.reporting_manager_id.data
        data["reporting_manager_id"] = uuid.UUID(rm) if rm else None
        if data["reporting_manager_id"] == emp.id:
            flash("Someone can't report to themselves.", "error")
            return redirect(url_for("employees.profile", emp_id=emp.id, tab="work"))
        try:
            people.change_employment(emp, data, form.effective_date.data, form.reason.data, current_user)
        except people.PeopleError as exc:
            db.session.rollback()
            flash(str(exc), "error")
            return redirect(url_for("employees.profile", emp_id=emp.id, tab="work"))
        db.session.commit()
        flash("Employment details updated.", "success")
    else:
        flash("Check the effective date.", "error")
    return redirect(url_for("employees.profile", emp_id=emp.id, tab="work"))


@bp.post("/<uuid:emp_id>/reveal/<what>")
def reveal(emp_id: uuid.UUID, what: str):
    if what not in ("aadhaar", "pan", "bank") or not EmptyForm().validate_on_submit():
        abort(400)
    emp = _emp_or_404(emp_id)
    value = people.reveal(emp, what, current_user)
    db.session.commit()
    label = {"aadhaar": "Aadhaar", "pan": "PAN", "bank": "Account number"}[what]
    if what == "bank" and value:
        acct = db.session.scalar(select(EmployeeBankAccount).where(EmployeeBankAccount.employee_id == emp.id,
                                                                   EmployeeBankAccount.is_primary.is_(True),
                                                                   EmployeeBankAccount.deleted_at.is_(None)))
        flash(f"Pay to {acct.account_holder} · {acct.bank_name} {acct.branch or ''} · A/c {value} · IFSC {acct.ifsc} "
              "(this view was logged)", "info")
    else:
        flash(f"{label}: {value or 'not on file'} (this view was logged)", "info")
    from app.security import safe_next
    return redirect(safe_next(request.form.get("next")) or url_for("employees.profile", emp_id=emp.id, tab="personal"))


@bp.post("/<uuid:emp_id>/login")
def login_access(emp_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    emp = _emp_or_404(emp_id)
    try:
        if emp.user_id:
            from app.services.accounts import issue_password_link
            user = db.session.get(User, emp.user_id)
            issue_password_link(user, "password_setup" if user.status == "pending_setup" else "password_reset",
                                actor=current_user)
            msg = f"Link emailed to {user.email}."
        else:
            people.grant_login(emp, current_user)
            msg = f"Portal login created; a password set-up link was emailed to {emp.email}."
    except people.PeopleError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        db.session.commit()
        flash(msg, "success")
    return redirect(url_for("employees.profile", emp_id=emp.id))


@bp.post("/<uuid:emp_id>/documents")
def upload_document(emp_id: uuid.UUID):
    from app.services import audit
    emp = _emp_or_404(emp_id)
    form = DocumentForm()
    if form.validate_on_submit() and form.file.data and getattr(form.file.data, "filename", ""):
        try:
            sens = "restricted" if form.category.data in RESTRICTED_DOCS else "confidential"
            f = save_upload(form.file.data, allowed=DOCUMENT_TYPES, folder="employees", sensitivity=sens,
                            actor=current_user)
        except StorageError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.add(FileLink(file_id=f.id, entity_type="employee", entity_id=emp.id,
                                    category=form.category.data, created_by=current_user.id))
            audit.record("upload_document", "employee", emp.id, module="employees",
                         refs={"category": form.category.data, "file": f.original_name})
            db.session.commit()
            flash("Document uploaded.", "success")
    else:
        flash("Choose a file to upload.", "error")
    return redirect(url_for("employees.profile", emp_id=emp.id, tab="documents"))


@bp.route("/quick-trainer", methods=["GET", "POST"])
def quick_trainer():
    """Add a past / guest trainer with just the basics, for tracking work and payments."""
    from app.blueprints.engagements.forms import bank_choices
    from app.models import Engagement, WorkshopSection
    from app.utils.params import as_date, as_uuid
    engs = db.session.scalars(select(Engagement).where(Engagement.deleted_at.is_(None))
                              .order_by(Engagement.start_date.desc().nullslast())).all()
    sections = db.session.scalars(select(WorkshopSection).where(WorkshopSection.deleted_at.is_(None))
                                  .order_by(WorkshopSection.sort_order)).all()
    values = dict(request.form) if request.method == "POST" else {"engagement_id": request.args.get("engagement_id", "")}
    if request.method == "POST":
        if not EmptyForm().validate_on_submit():
            abort(400)
        data = {k: request.form.get(k) for k in ("full_name", "email", "phone", "designation", "notes", "agreed_fee",
                                                 "amount_paid", "payment_method", "reference_no", "employee_type")}
        if data["employee_type"] not in ("trainer", "consultant", "employee", "intern"):
            data["employee_type"] = "trainer"
        data.update(engagement_id=as_uuid(request.form.get("engagement_id")), section_id=as_uuid(request.form.get("section_id")),
                    start_date=as_date(request.form.get("start_date")), end_date=as_date(request.form.get("end_date")),
                    paid_on=as_date(request.form.get("paid_on")), bank_account_id=as_uuid(request.form.get("bank_account_id")),
                    past=request.form.get("past") == "y")
        try:
            emp = people.quick_trainer(data, current_user)
        except (people.PeopleError, ValueError, ArithmeticError) as exc:
            db.session.rollback()
            flash(str(exc) or "Check the amounts.", "error")
        else:
            db.session.commit()
            flash(f"{emp.full_name} added as {emp.employee_code}.", "success")
            return redirect(url_for("employees.profile", emp_id=emp.id))
    return render_template("employees/quick_trainer.html", engs=engs, sections=sections, values=values,
                           banks=bank_choices(), methods=option_choices("payment_method", "— Select —"),
                           empty=EmptyForm(), today=today_ist())
