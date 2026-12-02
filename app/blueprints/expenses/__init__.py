"""Finance → Expenses & bills: expenses, claims review, reimbursement payouts, founder-wise summary, vendor bills."""
from __future__ import annotations

import uuid
from datetime import date

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from flask_wtf import FlaskForm
from flask_wtf.file import FileField
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from wtforms import BooleanField, DateField, DecimalField, HiddenField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, NumberRange, Optional

from app.blueprints.engagements.forms import (EXPENSE_GROUPS, bank_choices, expense_category_choices,
                                              option_choices)
from app.extensions import db
from app.utils.widgets import GroupedSelect
from app.models import ActivityLog, Bill, Engagement, Expense, User, Vendor
from app.security.decorators import require_admin
from app.services import bills as bsvc
from app.services import expenses as svc
from app.services.storage import DOCUMENT_TYPES, StorageError, save_upload
from app.utils.dates import today_ist

bp = Blueprint("expenses", __name__, url_prefix="/expenses")
bp.before_request(require_admin)

PAID_SOURCES = [("company_account", "Paid directly through the Fynity bank account"),
                ("founder_personal", "Paid personally by a founder"),
                ("employee_personal", "Paid personally by an employee / trainer")]
SOURCE_SHORT = {"company_account": "Fynity bank account", "founder_personal": "Founder (personal)",
                "employee_personal": "Employee (personal)"}


def engagement_choices():
    rows = db.session.scalars(select(Engagement).where(Engagement.deleted_at.is_(None), Engagement.archived_at.is_(None))
                              .order_by(Engagement.type, Engagement.code.desc())).all()
    out: dict = {"": [("", "— Not for a specific project (general / overhead) —")]}
    for label, t in (("Projects", "project"), ("Workshops", "workshop"), ("Programs", "program"), ("Events", "event")):
        items = [(str(e.id), f"{e.code} · {e.title[:60]}") for e in rows if e.type == t]
        if items:
            out[label] = items
    return out


def centre_choices():
    """Every centre / section, tagged with its engagement so the form only shows the chosen one's."""
    from app.models import WorkshopSection
    rows = db.session.execute(select(WorkshopSection.id, WorkshopSection.title, WorkshopSection.engagement_id)
                              .join(Engagement, Engagement.id == WorkshopSection.engagement_id)
                              .where(WorkshopSection.deleted_at.is_(None), Engagement.deleted_at.is_(None),
                                     Engagement.archived_at.is_(None))
                              .order_by(WorkshopSection.sort_order, WorkshopSection.title)).all()
    return [("", "— Whole program / not centre-specific —", {})] + [
        (str(r.id), r.title, {"data-eng": str(r.engagement_id)}) for r in rows]


def payee_choices():
    from app.models import Employee
    rows = db.session.execute(select(Employee.id, Employee.full_name, Employee.employee_code)
                              .where(Employee.deleted_at.is_(None), Employee.status == "active")
                              .order_by(Employee.full_name)).all()
    return [("", "— Not for a particular person —")] + [(str(r.id), f"{r.full_name} · {r.employee_code}") for r in rows]


def payer_choices():
    rows = db.session.scalars(select(User).where(User.status.in_(("active", "pending_setup")))
                              .order_by(User.role, User.full_name)).all()
    return [("", "—")] + [(str(u.id), f"{u.full_name} ({'Founder' if u.role == 'admin' else 'Employee'})") for u in rows]


class ExpenseForm(FlaskForm):
    expense_date = DateField("Date", validators=[DataRequired()])
    category_id = SelectField("Category", choices=[], widget=GroupedSelect(), description="Project-related: project / workshop / program / "
                              "event expenses. Other business: gifts, laptops & equipment, office, general.")
    description = StringField("What was it for?", validators=[DataRequired(), Length(max=300)])
    amount = DecimalField("Amount (₹)", places=2, validators=[DataRequired(), NumberRange(min=0.01)])
    engagement_id = SelectField("Which project / workshop / program / event", choices=[], validators=[Optional()],
                                widget=GroupedSelect(),
                                description="Required for project-related expenses.")
    section_id = SelectField("Centre / section", choices=[], validators=[Optional()], validate_choice=False,
                             render_kw={"data-filter-by": "engagement_id", "data-filter-attr": "eng"},
                             description="For programs with several centres (or workshop sections).")
    payee_employee_id = SelectField("For trainer / staff member", choices=[], validators=[Optional()],
                                    description="Trainer payments, travel or stay for a person — shows on their cost line.")
    paid_source = SelectField("Payment source", choices=PAID_SOURCES)
    bank_account_id = SelectField("Company account", choices=[], validators=[Optional()])
    paid_by_user_id = SelectField("Paid personally by", choices=[], validators=[Optional()])
    submit_claim = BooleanField("Claim reimbursement now", default=True)
    payment_method = SelectField("Method", choices=[], validators=[Optional()])
    reference_no = StringField("Reference", validators=[Optional(), Length(max=80)])
    receipt = FileField("Receipt / bill photo")
    notes = TextAreaField("Notes", validators=[Optional(), Length(max=1000)])
    idempotency_key = HiddenField()

    def load(self):
        self.category_id.choices = expense_category_choices(with_blank=True)
        self.engagement_id.choices = engagement_choices()
        self.section_id.choices = centre_choices()
        self.payee_employee_id.choices = payee_choices()
        self.bank_account_id.choices = [("", "—")] + bank_choices()
        self.paid_by_user_id.choices = payer_choices()
        self.payment_method.choices = option_choices("payment_method")
        return self


class ReviewForm(FlaskForm):
    decision = HiddenField()
    note = TextAreaField("Note", validators=[Optional(), Length(max=500)])


class ReasonForm(FlaskForm):
    reason = TextAreaField("Reason", validators=[DataRequired(), Length(max=500)])


class PayoutForm(FlaskForm):
    paid_date = DateField("Paid on", validators=[DataRequired()])
    bank_account_id = SelectField("From account", choices=[])
    payment_method = SelectField("Method", choices=[], validators=[DataRequired()])
    reference_no = StringField("Reference (UTR)", validators=[Optional(), Length(max=80)])
    idempotency_key = HiddenField()


class BillForm(FlaskForm):
    vendor_id = SelectField("Vendor", choices=[])
    vendor_bill_no = StringField("Vendor's bill number", validators=[Optional(), Length(max=60)])
    bill_date = DateField("Bill date", validators=[DataRequired()])
    due_date = DateField("Due date", validators=[Optional()])
    category_id = SelectField("Category", choices=[], widget=GroupedSelect())
    engagement_id = SelectField("For project / workshop", choices=[], validators=[Optional()], widget=GroupedSelect())
    description = StringField("Description", validators=[Optional(), Length(max=300)])
    amount_before_tax = DecimalField("Amount before tax (₹)", places=2, validators=[DataRequired(), NumberRange(min=0.01)])
    tax_amount = DecimalField("GST on bill (₹)", places=2, default=0, validators=[Optional(), NumberRange(min=0)])
    tds_amount = DecimalField("TDS we deduct (₹)", places=2, default=0, validators=[Optional(), NumberRange(min=0)])
    bill_file = FileField("Vendor's bill (PDF / photo)")
    notes = TextAreaField("Notes", validators=[Optional(), Length(max=1000)])

    def load(self):
        self.vendor_id.choices = [("", "— Select vendor —")] + [(str(v.id), v.name) for v in db.session.scalars(
            select(Vendor).where(Vendor.deleted_at.is_(None), Vendor.is_active.is_(True)).order_by(Vendor.name))]
        self.category_id.choices = expense_category_choices(with_blank=True)
        self.engagement_id.choices = engagement_choices()
        return self


class BillPayForm(ExpenseForm):
    pass


def _uuid(v):
    return uuid.UUID(v) if v else None


# ------------------------------------------------------------------ list & dashboard

def _export_expenses(rows, fmt):
    from app.services import exports
    cols = [("Expense no.", "text"), ("Date", "date"), ("Description", "text"), ("Amount", "money"),
            ("Category", "text"), ("Category group", "text"), ("Paid from", "text"), ("Paid by", "text"),
            ("Bank / cash account", "text"), ("Payment method", "text"), ("Reference", "text"), ("Vendor", "text"),
            ("Vendor GSTIN", "text"), ("Vendor bill", "text"), ("Paid to (employee / trainer)", "text"),
            ("Employee ID", "text"), ("Linked to", "text"), ("Title", "text"), ("Section / centre", "text"),
            ("Claim status", "text"), ("Reviewed by", "text"), ("Reviewed on", "datetime"), ("Review note", "text"),
            ("Receipt attached", "text"), ("Notes", "text"), ("Recorded by", "text"), ("Recorded on", "datetime")]
    out = [[r["expense_no"], r["expense_date"], r["description"], r["amount"], r["category_name"], r["group_name"],
            "Company account" if r["paid_source"] == "company_account" else "Personal (to reimburse)",
            r["payer_name"], r["bank_name"], r["payment_method"], r["reference_no"], r["vendor_name"],
            r["vendor_gstin"], r["bill_ref"], r["payee_name"], r["payee_code"],
            f"{r['eng_type'].capitalize()} {r['eng_code']}" if r["eng_code"] else None, r["eng_title"],
            r["section_title"], svc.CLAIM_LABELS.get(r["claim_status"], r["claim_status"]), r["reviewer"],
            r["reviewed_at"], r["review_note"], "Yes" if r["has_receipt"] else "No", r["notes"], r["recorded_by"],
            r["created_at"]] for r in rows]
    return exports.respond("expenses", cols, out, fmt, actor=current_user, module="expenses")


@bp.get("/")
def index():
    f = {k: request.args.get(k) or "" for k in ("q", "claim", "source", "category", "group", "from", "to")}
    where, params = ["x.status = 'active'"], {}
    if f["group"] in EXPENSE_GROUPS:
        where.append("p.code = :grp"); params["grp"] = f["group"]
    else:
        f["group"] = ""
    if f["claim"] == "pending":
        where.append("x.claim_status IN ('submitted','under_review')")
    elif f["claim"] == "to_pay":
        where.append("x.claim_status IN ('approved','reimbursement_pending')")
    elif f["claim"]:
        where.append("x.claim_status = :cl"); params["cl"] = f["claim"]
    if f["source"] in SOURCE_SHORT:
        where.append("x.paid_source = :src"); params["src"] = f["source"]
    else:
        f["source"] = ""
    if f["category"]:
        try:
            params["cat"] = uuid.UUID(f["category"])
            where.append("x.category_id = :cat")
        except ValueError:
            f["category"] = ""
    if f["from"]:
        where.append("x.expense_date >= CAST(:df AS date)"); params["df"] = f["from"]
    if f["to"]:
        where.append("x.expense_date <= CAST(:dt AS date)"); params["dt"] = f["to"]
    if f["q"]:
        where.append("(x.description ILIKE :q OR x.expense_no ILIKE :q OR e.code ILIKE :q OR u.full_name ILIKE :q)")
        params["q"] = f"%{f['q']}%"
    from app.services import exports
    fmt = exports.wanted()
    rows = db.session.execute(text(f"""
        SELECT x.*, c.name AS category_name, p.name AS group_name, e.code AS eng_code, u.full_name AS payer_name,
               v.name AS vendor_name, v.gstin AS vendor_gstin, cb.full_name AS recorded_by, e.title AS eng_title,
               e.type AS eng_type, s.title AS section_title, pe.full_name AS payee_name, pe.employee_code AS payee_code,
               ba.name AS bank_name, bl.bill_ref, rv.full_name AS reviewer, (x.receipt_file_id IS NOT NULL) AS has_receipt
        FROM expenses x JOIN finance_categories c ON c.id = x.category_id
        LEFT JOIN finance_categories p ON p.id = c.parent_id LEFT JOIN users cb ON cb.id = x.created_by
        LEFT JOIN engagements e ON e.id = x.engagement_id LEFT JOIN users u ON u.id = x.paid_by_user_id
        LEFT JOIN vendors v ON v.id = x.vendor_id LEFT JOIN workshop_sections s ON s.id = x.section_id
        LEFT JOIN employees pe ON pe.id = x.payee_employee_id LEFT JOIN bank_accounts ba ON ba.id = x.bank_account_id
        LEFT JOIN bills bl ON bl.id = x.bill_id LEFT JOIN users rv ON rv.id = x.reviewed_by
        WHERE {' AND '.join(where)} ORDER BY x.expense_date DESC, x.created_at DESC
        {'' if fmt else 'LIMIT 300'}"""), params).mappings().all()
    if fmt:
        return _export_expenses(rows, fmt)
    stats = db.session.execute(text("""
        SELECT coalesce(sum(amount),0) total,
               coalesce(sum(amount) FILTER (WHERE paid_source='company_account'),0) company,
               coalesce(sum(amount) FILTER (WHERE paid_source<>'company_account'),0) personal,
               coalesce(sum(amount) FILTER (WHERE claim_status IN ('submitted','under_review')),0) in_review,
               count(*) FILTER (WHERE claim_status IN ('submitted','under_review')) in_review_n,
               coalesce(sum(amount) FILTER (WHERE claim_status IN ('approved','reimbursement_pending')),0) to_pay
        FROM expenses WHERE status='active'""")).mappings().one()
    by_cat = db.session.execute(text("""
        SELECT c.name, sum(x.amount) amt FROM expenses x JOIN finance_categories c ON c.id = x.category_id
        WHERE x.status='active' GROUP BY c.name ORDER BY 2 DESC LIMIT 8""")).all()
    by_group = db.session.execute(text("""
        SELECT coalesce(p.name, 'Uncategorised') AS name, sum(x.amount) amt FROM expenses x
        JOIN finance_categories c ON c.id = x.category_id LEFT JOIN finance_categories p ON p.id = c.parent_id
        WHERE x.status='active' GROUP BY 1 ORDER BY 2 DESC""")).all()
    return render_template("expenses/index.html", rows=rows, stats=stats, by_cat=by_cat, f=f,
                           labels=svc.CLAIM_LABELS, cats=expense_category_choices(), groups=EXPENSE_GROUPS,
                           people=svc.personal_summary(), sources=SOURCE_SHORT, by_group=by_group)


@bp.route("/new", methods=["GET", "POST"])
def new():
    form = ExpenseForm().load()
    if request.method == "GET":
        form.expense_date.data = today_ist()
        form.idempotency_key.data = uuid.uuid4().hex
        if request.args.get("engagement_id"):
            form.engagement_id.data = request.args["engagement_id"]
        if request.args.get("section_id"):
            form.section_id.data = request.args["section_id"]
    if form.validate_on_submit():
        try:
            rf = None
            if form.receipt.data and getattr(form.receipt.data, "filename", ""):
                rf = save_upload(form.receipt.data, allowed=DOCUMENT_TYPES, folder="expenses",
                                 sensitivity="confidential", actor=current_user).id
            e = svc.record_expense(expense_date=form.expense_date.data, category_id=_uuid(form.category_id.data),
                                   description=form.description.data, amount=form.amount.data,
                                   paid_source=form.paid_source.data, paid_by_user_id=_uuid(form.paid_by_user_id.data),
                                   bank_account_id=_uuid(form.bank_account_id.data),
                                   engagement_id=_uuid(form.engagement_id.data), payment_method=form.payment_method.data,
                                   reference_no=form.reference_no.data, receipt_file_id=rf, notes=form.notes.data,
                                   submit_claim=form.submit_claim.data, idempotency_key=form.idempotency_key.data,
                                   section_id=_uuid(form.section_id.data),
                                   payee_employee_id=_uuid(form.payee_employee_id.data), actor=current_user)
        except IntegrityError:
            db.session.rollback()
            flash("Already recorded.", "info")
            return redirect(url_for("expenses.index"))
        except ValueError as exc:            # ExpenseError, LedgerError, StorageError
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(f"Recorded {e.expense_no}.", "success")
            return redirect(url_for("expenses.detail", exp_id=e.id))
    return render_template("expenses/form.html", form=form)


@bp.route("/<uuid:exp_id>", methods=["GET", "POST"])
def detail(exp_id: uuid.UUID):
    e = db.session.get(Expense, exp_id) or abort(404)
    rf, cf = ReviewForm(prefix="rv"), ReasonForm(prefix="cx")
    if request.method == "POST":
        try:
            action = request.form.get("action")
            if action in ("approve", "reject") and rf.validate_on_submit():
                svc.review(e, action, rf.note.data, current_user)
            elif action == "submit":
                svc.submit_claim(e, current_user)
            elif action == "cancel" and cf.validate_on_submit():
                svc.cancel(e, cf.reason.data, current_user)
            else:
                raise svc.ExpenseError("Fill in the required note or reason.")
        except (svc.ExpenseError, ValueError) as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Updated.", "success")
        return redirect(url_for("expenses.detail", exp_id=e.id))
    info = db.session.execute(text("""
        SELECT c.name AS category_name, e.code AS eng_code, e.title AS eng_title, e.type AS eng_type, e.id AS eng_id,
               u.full_name AS payer_name, r.full_name AS reviewer_name, b.name AS bank_name, v.name AS vendor_name,
               bl.bill_ref, bl.id AS bill_id
        FROM expenses x JOIN finance_categories c ON c.id = x.category_id
        LEFT JOIN engagements e ON e.id = x.engagement_id LEFT JOIN users u ON u.id = x.paid_by_user_id
        LEFT JOIN users r ON r.id = x.reviewed_by LEFT JOIN bank_accounts b ON b.id = x.bank_account_id
        LEFT JOIN vendors v ON v.id = x.vendor_id LEFT JOIN bills bl ON bl.id = x.bill_id WHERE x.id = :i"""),
        {"i": e.id}).mappings().one()
    history = db.session.scalars(select(ActivityLog).where(ActivityLog.entity_id == e.id)
                                 .order_by(ActivityLog.occurred_at.desc())).all()
    return render_template("expenses/detail.html", e=e, info=info, rf=rf, cf=cf, labels=svc.CLAIM_LABELS,
                           history=history, sources=dict(PAID_SOURCES))


@bp.route("/payouts", methods=["GET", "POST"])
def payouts():
    form = PayoutForm()
    form.bank_account_id.choices = bank_choices()
    form.payment_method.choices = option_choices("payment_method", "— Select —")
    if request.method == "POST" and form.validate_on_submit():
        ids = [uuid.UUID(x) for x in request.form.getlist("expense_ids")]
        payee = _uuid(request.form.get("payee_id"))
        try:
            r = svc.reimburse(payee, ids, paid_date=form.paid_date.data, bank_account_id=uuid.UUID(form.bank_account_id.data),
                              payment_method=form.payment_method.data, reference_no=form.reference_no.data,
                              idempotency_key=form.idempotency_key.data or uuid.uuid4().hex, actor=current_user)
        except (svc.ExpenseError, ValueError) as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(f"Paid ₹{r.amount:,.2f}. The ledger has the debit and the claims are marked reimbursed.", "success")
        return redirect(url_for("expenses.payouts"))
    form.paid_date.data = today_ist()
    form.idempotency_key.data = uuid.uuid4().hex
    rows = db.session.execute(text("""
        SELECT x.id, x.expense_no, x.expense_date, x.description, x.amount, x.paid_by_user_id, u.full_name, u.role
        FROM expenses x JOIN users u ON u.id = x.paid_by_user_id
        WHERE x.status='active' AND x.claim_status IN ('approved','reimbursement_pending')
        ORDER BY u.full_name, x.expense_date""")).mappings().all()
    groups: dict = {}
    for r in rows:
        groups.setdefault((r.paid_by_user_id, r.full_name, r.role), []).append(r)
    return render_template("expenses/payouts.html", groups=groups, form=form)


# ------------------------------------------------------------------ bills

@bp.get("/bills")
def bills():
    status = request.args.get("status") or ""
    where, params = ["1=1"], {}
    if status:
        where.append("b.status = :s"); params["s"] = status
    rows = db.session.execute(text(f"""
        SELECT b.*, v.name AS vendor_name, c.name AS category_name, e.code AS eng_code,
               coalesce((SELECT sum(x.amount) FROM expenses x WHERE x.bill_id = b.id AND x.status='active'),0) paid
        FROM bills b JOIN vendors v ON v.id = b.vendor_id JOIN finance_categories c ON c.id = b.category_id
        LEFT JOIN engagements e ON e.id = b.engagement_id WHERE {' AND '.join(where)}
        ORDER BY b.bill_date DESC, b.created_at DESC LIMIT 300"""), params).mappings().all()
    return render_template("expenses/bills.html", rows=rows, status=status)


@bp.route("/bills/new", methods=["GET", "POST"])
def bill_new():
    form = BillForm().load()
    if request.method == "GET":
        form.bill_date.data = today_ist()
    if form.validate_on_submit():
        try:
            fid = None
            if form.bill_file.data and getattr(form.bill_file.data, "filename", ""):
                fid = save_upload(form.bill_file.data, allowed=DOCUMENT_TYPES, folder="bills", actor=current_user).id
            b = bsvc.save_bill(None, {**form.data, "vendor_id": _uuid(form.vendor_id.data),
                                      "category_id": _uuid(form.category_id.data),
                                      "engagement_id": _uuid(form.engagement_id.data), "bill_file_id": fid}, current_user)
        except (bsvc.BillError, StorageError) as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(f"Bill {b.bill_ref} recorded.", "success")
            return redirect(url_for("expenses.bill_detail", bill_id=b.id))
    return render_template("expenses/bill_form.html", form=form)


@bp.route("/bills/<uuid:bill_id>", methods=["GET", "POST"])
def bill_detail(bill_id: uuid.UUID):
    b = db.session.get(Bill, bill_id) or abort(404)
    pay = BillPayForm(prefix="p").load()
    cf = ReasonForm(prefix="cx")
    if request.method == "POST":
        try:
            if request.form.get("action") == "cancel":
                if not cf.validate_on_submit():
                    raise bsvc.BillError("A reason is required.")
                bsvc.cancel(b, cf.reason.data, current_user)
                msg = "Bill cancelled."
            elif pay.validate_on_submit():
                bsvc.pay(b, amount=pay.amount.data, paid_date=pay.expense_date.data, paid_source=pay.paid_source.data,
                         bank_account_id=_uuid(pay.bank_account_id.data), paid_by_user_id=_uuid(pay.paid_by_user_id.data),
                         payment_method=pay.payment_method.data, reference_no=pay.reference_no.data,
                         idempotency_key=pay.idempotency_key.data or None, actor=current_user)
                msg = "Payment recorded."
            else:
                raise bsvc.BillError("Check the payment details.")
        except (bsvc.BillError, ValueError) as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(msg, "success")
        return redirect(url_for("expenses.bill_detail", bill_id=b.id))
    due = bsvc.payable(b) - bsvc.paid_amount(b.id)
    pay.expense_date.data, pay.amount.data, pay.description.data = today_ist(), due if due > 0 else None, "Bill payment"
    pay.category_id.data, pay.idempotency_key.data = str(b.category_id), uuid.uuid4().hex
    vendor = db.session.get(Vendor, b.vendor_id)
    payments = db.session.scalars(select(Expense).where(Expense.bill_id == b.id).order_by(Expense.expense_date)).all()
    return render_template("expenses/bill_detail.html", b=b, vendor=vendor, payments=payments, pay=pay, cf=cf, due=due,
                           labels=svc.CLAIM_LABELS)


@bp.get("/bills/<uuid:bill_id>/pdf")
def bill_pdf(bill_id: uuid.UUID):
    b = db.session.get(Bill, bill_id) or abort(404)
    resp = Response(bsvc.render_pdf(b), mimetype="application/pdf")
    resp.headers["Content-Disposition"] = f'inline; filename="{b.bill_ref}.pdf"'
    return resp
