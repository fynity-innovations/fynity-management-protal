"""Finance → Transactions: the ledger, manual entries, reversals and detail edits. Admin-only."""
from __future__ import annotations

import uuid
from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from flask_wtf import FlaskForm
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from wtforms import BooleanField, DateField, DecimalField, HiddenField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, NumberRange, Optional

from app.blueprints.engagements.forms import bank_choices, category_choices, option_choices
from app.extensions import db
from app.models import ActivityLog, Engagement, Transaction, User
from app.security.decorators import require_admin
from app.services import audit, ledger
from app.utils.dates import today_ist

bp = Blueprint("finance", __name__, url_prefix="/transactions")
bp.before_request(require_admin)


class TxnForm(FlaskForm):
    direction = SelectField("Type", choices=[("credit", "Money in (credit)"), ("debit", "Money out (debit)")])
    category_id = SelectField("Category", choices=[], validate_choice=False, validators=[DataRequired()])
    bank_account_id = SelectField("Account", choices=[])
    amount = DecimalField("Amount (₹)", places=2, validators=[DataRequired(), NumberRange(min=0.01)])
    txn_date = DateField("Date", validators=[DataRequired()])
    description = StringField("Description", validators=[DataRequired(), Length(max=300)])
    counterparty_name = StringField("Paid by / paid to", validators=[Optional(), Length(max=150)])
    payment_method = SelectField("Method", choices=[], validators=[Optional()])
    reference_no = StringField("Reference (UTR / cheque)", validators=[Optional(), Length(max=80)])
    engagement_id = SelectField("Related project / workshop", choices=[], validators=[Optional()])
    idempotency_key = HiddenField()
    confirm_duplicate_reference = BooleanField("Yes, this is a separate payment with the same reference")

    def load_choices(self):
        self.category_id.choices = category_choices()
        self.bank_account_id.choices = bank_choices()
        self.payment_method.choices = option_choices("payment_method")
        engs = db.session.scalars(select(Engagement).where(Engagement.deleted_at.is_(None),
                                                           Engagement.archived_at.is_(None))
                                  .order_by(Engagement.code.desc())).all()
        self.engagement_id.choices = [("", "—")] + [(str(e.id), f"{e.code} · {e.title}") for e in engs]
        return self


class TxnEditForm(FlaskForm):
    description = StringField("Description", validators=[DataRequired(), Length(max=300)])
    category_id = SelectField("Category", choices=[])
    counterparty_name = StringField("Paid by / paid to", validators=[Optional(), Length(max=150)])
    payment_method = SelectField("Method", choices=[], validators=[Optional()])
    reference_no = StringField("Reference", validators=[Optional(), Length(max=80)])
    reason = TextAreaField("Reason for the change", validators=[DataRequired(), Length(max=500)])


class ReverseForm(FlaskForm):
    reason = TextAreaField("Reason", validators=[DataRequired(), Length(max=500)])


def _parse_date(v):
    try:
        return date.fromisoformat(v) if v else None
    except ValueError:
        return None


@bp.get("/")
def index():
    from app.utils.params import as_uuid
    f = {k: request.args.get(k) or "" for k in ("bank", "direction", "category", "q", "from", "to", "source",
                                                 "linked", "status")}
    where, params = ["1=1"], {}
    if as_uuid(f["bank"]):
        where.append("t.bank_account_id = :bank"); params["bank"] = as_uuid(f["bank"])
    else:
        f["bank"] = ""
    if f["direction"] in ("credit", "debit"):
        where.append("t.direction = :dir"); params["dir"] = f["direction"]
    if as_uuid(f["category"]):
        where.append("(t.category_id = :cat OR t.category_id IN (SELECT id FROM finance_categories WHERE parent_id = :cat))")
        params["cat"] = as_uuid(f["category"])
    else:
        f["category"] = ""
    if f["source"] in SOURCES:
        where.append("t.source_type = :src"); params["src"] = f["source"]
    else:
        f["source"] = ""
    if f["linked"] in ("project", "workshop", "program", "event"):
        where.append("e.type = :lt"); params["lt"] = f["linked"]
    elif f["linked"] == "none":
        where.append("t.engagement_id IS NULL")
    else:
        f["linked"] = ""
    if f["status"] in ("posted", "reversed"):
        where.append("t.status = :tst"); params["tst"] = f["status"]
    else:
        f["status"] = ""
    if _parse_date(f["from"]):
        where.append("t.txn_date >= :dfrom"); params["dfrom"] = _parse_date(f["from"])
    if _parse_date(f["to"]):
        where.append("t.txn_date <= :dto"); params["dto"] = _parse_date(f["to"])
    if f["q"]:
        where.append("(t.description ILIKE :q OR t.txn_no ILIKE :q OR t.reference_no ILIKE :q "
                     "OR t.counterparty_name ILIKE :q OR e.code ILIKE :q)")
        params["q"] = f"%{f['q']}%"
    w = " AND ".join(where)
    from app.services import exports
    if (fmt := exports.wanted()):
        return _export_transactions(w, params, fmt)
    rows = db.session.execute(text(f"""
        SELECT t.*, c.name AS category_name, b.name AS bank_name, e.code AS eng_code, e.type AS eng_type,
               e.id AS eng_id, cl.name AS client_name
        FROM transactions t
        JOIN finance_categories c ON c.id = t.category_id
        JOIN bank_accounts b ON b.id = t.bank_account_id
        LEFT JOIN engagements e ON e.id = t.engagement_id
        LEFT JOIN clients cl ON cl.id = t.client_id
        WHERE {w} ORDER BY t.txn_date DESC, t.created_at DESC LIMIT 300"""), params).mappings().all()
    totals = db.session.execute(text(f"""
        SELECT coalesce(sum(t.amount) FILTER (WHERE t.direction='credit'),0) credits,
               coalesce(sum(t.amount) FILTER (WHERE t.direction='debit'),0) debits
        FROM transactions t LEFT JOIN engagements e ON e.id = t.engagement_id WHERE {w}"""), params).mappings().one()
    banks = db.session.execute(text("SELECT * FROM v_bank_balances ORDER BY name")).mappings().all()
    return render_template("finance/transactions.html", rows=rows, totals=totals, banks=banks, f=f,
                           bank_opts=bank_choices(), cat_opts=_category_filter_options(), sources=SOURCES,
                           reverse_form=ReverseForm())


def _export_transactions(where: str, params: dict, fmt: str):
    """Every matching ledger entry (no 300-row limit) with all links — for the accountant / income-tax filing."""
    from flask_login import current_user
    from app.services import exports
    rows = db.session.execute(text(f"""
        SELECT t.txn_no, t.txn_date, t.direction, t.amount, t.description, t.counterparty_name, t.payment_method,
               t.reference_no, t.source_type, t.status, t.reversal_reason, t.created_at,
               c.name AS category_name, pc.name AS category_group, b.name AS bank_name,
               e.code AS eng_code, e.type AS eng_type, e.title AS eng_title, cl.name AS client_name,
               cl.gstin AS client_gstin, v.name AS vendor_name, v.gstin AS vendor_gstin, emp.full_name AS employee_name,
               emp.employee_code, u.full_name AS person_name, r.txn_no AS reversal_of, cb.full_name AS entered_by,
               (t.proof_file_id IS NOT NULL) AS has_proof
        FROM transactions t
        JOIN finance_categories c ON c.id = t.category_id
        LEFT JOIN finance_categories pc ON pc.id = c.parent_id
        JOIN bank_accounts b ON b.id = t.bank_account_id
        LEFT JOIN engagements e ON e.id = t.engagement_id
        LEFT JOIN clients cl ON cl.id = t.client_id
        LEFT JOIN vendors v ON v.id = t.vendor_id
        LEFT JOIN employees emp ON emp.id = t.employee_id
        LEFT JOIN users u ON u.id = t.user_id
        LEFT JOIN transactions r ON r.id = t.reversal_of_id
        LEFT JOIN users cb ON cb.id = t.created_by
        WHERE {where} ORDER BY t.txn_date, t.created_at"""), params).mappings().all()
    cols = [("Txn no.", "text"), ("Date", "date"), ("Type", "text"), ("Money in", "money"), ("Money out", "money"),
            ("Description", "text"), ("Category", "text"), ("Category group", "text"), ("Bank / cash account", "text"),
            ("Payment method", "text"), ("Reference (UTR / cheque)", "text"), ("Party", "text"),
            ("Client", "text"), ("Client GSTIN", "text"), ("Vendor", "text"), ("Vendor GSTIN", "text"),
            ("Employee", "text"), ("Employee ID", "text"), ("Founder / person", "text"), ("Linked to", "text"),
            ("Linked title", "text"), ("Source", "text"), ("Status", "text"), ("Reverses", "text"),
            ("Reversal reason", "text"), ("Proof attached", "text"), ("Entered by", "text"), ("Entered on", "datetime")]
    out = [[r["txn_no"], r["txn_date"], "Money in" if r["direction"] == "credit" else "Money out",
            r["amount"] if r["direction"] == "credit" else None, r["amount"] if r["direction"] == "debit" else None,
            r["description"], r["category_name"], r["category_group"], r["bank_name"], r["payment_method"],
            r["reference_no"], r["counterparty_name"], r["client_name"], r["client_gstin"], r["vendor_name"],
            r["vendor_gstin"], r["employee_name"], r["employee_code"], r["person_name"],
            f"{r['eng_type'].capitalize()} {r['eng_code']}" if r["eng_code"] else None, r["eng_title"],
            SOURCES.get(r["source_type"], r["source_type"]), r["status"].capitalize(), r["reversal_of"],
            r["reversal_reason"], "Yes" if r["has_proof"] else "No", r["entered_by"], r["created_at"]]
           for r in rows]
    return exports.respond("transactions", cols, out, fmt, actor=current_user, module="finance")


SOURCES = {"manual": "Manual entry", "receipt": "Client payment", "expense": "Expense", "bill_payment": "Bill payment",
           "payslip": "Salary", "reimbursement": "Reimbursement", "reversal": "Reversal"}


def _category_filter_options():
    """Money in / money out, with expense groups (selecting a group matches all its sub-categories)."""
    from app.models import FinanceCategory
    cats = db.session.scalars(select(FinanceCategory).order_by(FinanceCategory.name)).all()
    by_parent: dict = {}
    for c in cats:
        by_parent.setdefault(c.parent_id, []).append(c)
    out = {"Money in": [(str(c.id), c.name) for c in by_parent.get(None, []) if c.direction == "credit"]}
    out["Money out"] = []
    for c in by_parent.get(None, []):
        if c.direction != "debit":
            continue
        kids = by_parent.get(c.id, [])
        out["Money out"].append((str(c.id), f"{c.name} (all)" if kids else c.name))
        out["Money out"] += [(str(k.id), f"   – {k.name}") for k in kids]
    return out


@bp.route("/new", methods=["GET", "POST"])
def new():
    form = TxnForm().load_choices()
    duplicate_of = None
    if request.method == "GET":
        form.txn_date.data = today_ist()
        form.idempotency_key.data = uuid.uuid4().hex
        form.direction.data = request.args.get("direction") or "debit"
    if form.validate_on_submit():
        existing = db.session.scalar(select(Transaction).where(Transaction.idempotency_key == form.idempotency_key.data))
        if existing:
            flash(f"Already recorded as {existing.txn_no}.", "info")
            return redirect(url_for("finance.index"))
        dup = ledger.find_reference(form.reference_no.data)
        if dup and not form.confirm_duplicate_reference.data:
            duplicate_of = dup.txn_no
        else:
            try:
                t = ledger.post(direction=form.direction.data, amount=form.amount.data, txn_date=form.txn_date.data,
                                bank_account_id=uuid.UUID(form.bank_account_id.data),
                                category_id=uuid.UUID(form.category_id.data), description=form.description.data,
                                counterparty_name=form.counterparty_name.data,
                                payment_method=form.payment_method.data or None, reference_no=form.reference_no.data,
                                engagement_id=uuid.UUID(form.engagement_id.data) if form.engagement_id.data else None,
                                idempotency_key=form.idempotency_key.data or None, actor=current_user)
                if dup:
                    audit.record("confirm_duplicate_reference", "transaction", t.id, module="finance",
                                 reason=f"Same reference as {dup.txn_no}")
                db.session.commit()
            except ledger.LedgerError as exc:
                db.session.rollback()
                flash(str(exc), "error")
            except IntegrityError:
                db.session.rollback()
                flash("This entry was already recorded.", "info")
                return redirect(url_for("finance.index"))
            else:
                flash(f"Posted {t.txn_no}.", "success")
                return redirect(url_for("finance.index"))
    return render_template("finance/txn_form.html", form=form, duplicate_of=duplicate_of)


def _txn_or_404(txn_id) -> Transaction:
    t = db.session.get(Transaction, txn_id)
    if t is None:
        abort(404)
    return t


@bp.route("/<uuid:txn_id>", methods=["GET", "POST"])
def detail(txn_id: uuid.UUID):
    t = _txn_or_404(txn_id)
    form = TxnEditForm(obj=t)
    form.category_id.choices = category_choices(t.direction)
    form.payment_method.choices = option_choices("payment_method")
    if request.method == "GET":
        form.category_id.data = str(t.category_id)
    if form.validate_on_submit():
        try:
            ledger.edit_details(t, {**form.data, "category_id": uuid.UUID(form.category_id.data)},
                                form.reason.data, current_user)
        except ledger.LedgerError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Details updated.", "success")
            return redirect(url_for("finance.detail", txn_id=t.id))
    info = db.session.execute(text("""
        SELECT c.name AS category_name, b.name AS bank_name, e.code AS eng_code, e.title AS eng_title, e.type AS eng_type,
               cl.name AS client_name, r.txn_no AS reversal_no, r.id AS reversal_id, o.txn_no AS original_no
        FROM transactions t JOIN finance_categories c ON c.id = t.category_id JOIN bank_accounts b ON b.id = t.bank_account_id
        LEFT JOIN engagements e ON e.id = t.engagement_id LEFT JOIN clients cl ON cl.id = t.client_id
        LEFT JOIN transactions r ON r.reversal_of_id = t.id LEFT JOIN transactions o ON o.id = t.reversal_of_id
        WHERE t.id = :i"""), {"i": t.id}).mappings().one()
    history = db.session.scalars(select(ActivityLog).where(ActivityLog.entity_id == t.id)
                                 .order_by(ActivityLog.occurred_at.desc())).all()
    return render_template("finance/txn_detail.html", t=t, info=info, form=form, reverse_form=ReverseForm(),
                           history=history, user_names=dict(db.session.execute(select(User.id, User.full_name)).all()))


@bp.post("/<uuid:txn_id>/reverse")
def reverse(txn_id: uuid.UUID):
    t = _txn_or_404(txn_id)
    form = ReverseForm()
    if not form.validate_on_submit():
        flash("A reason is required to reverse a transaction.", "error")
        return redirect(url_for("finance.detail", txn_id=t.id))
    if t.source_type == "receipt":
        flash("This entry came from a client payment. Reverse the payment from its project / workshop page "
              "so the payment phase is corrected too.", "error")
        return redirect(url_for("finance.detail", txn_id=t.id))
    try:
        r = ledger.reverse(t, form.reason.data, current_user)
    except ledger.LedgerError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        db.session.commit()
        flash(f"{t.txn_no} reversed by {r.txn_no}.", "success")
    return redirect(url_for("finance.detail", txn_id=t.id))
