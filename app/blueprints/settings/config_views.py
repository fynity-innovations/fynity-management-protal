"""Settings → Company, Bank accounts, Lists, Number series. Registered on the admin-only settings blueprint."""
from __future__ import annotations

import uuid

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select, text

from app.blueprints.auth.forms import EmptyForm
from app.blueprints.settings import bp
from app.blueprints.settings.forms import (BankForm, CategoryForm, CompanyForm, OptionForm, SeriesForm, SkillForm,
                                           TaxRateForm)
from app.extensions import db
from app.models import BankAccount, File, FinanceCategory, MasterOption, Skill, TaxRate
from app.services import masterdata as md
from app.services.storage import IMAGE_TYPES, StorageError, file_url, save_upload


# ------------------------------------------------------------------ company

@bp.route("/company", methods=["GET", "POST"])
def company():
    c = md.company()
    form = CompanyForm(obj=c)
    if request.method == "GET":
        form.fy_start_month.data = c.fy_start_month
    if form.validate_on_submit():
        data = {k: v for k, v in form.data.items() if k in md.COMPANY_FIELDS}
        try:
            for field, attr in (("logo", "logo_file_id"), ("signature", "signature_file_id")):
                upload = getattr(form, field).data
                if upload and getattr(upload, "filename", ""):
                    f = save_upload(upload, allowed=IMAGE_TYPES, max_bytes=2 * 1024 * 1024, folder="company",
                                    actor=current_user)
                    data[attr] = f.id
            md.update_company(data, current_user)
        except (StorageError, md.SettingsError) as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Company details saved.", "success")
            return redirect(url_for("settings.company"))
    logo = db.session.get(File, c.logo_file_id) if c.logo_file_id else None
    signature = db.session.get(File, c.signature_file_id) if c.signature_file_id else None
    return render_template("settings/company.html", form=form, logo_url=file_url(logo),
                           signature_url=file_url(signature), tab="company")


# ------------------------------------------------------------------ bank accounts

@bp.get("/banks")
def banks():
    rows = db.session.execute(text(
        "SELECT b.*, v.credits, v.debits, v.balance, v.last_reconciled FROM bank_accounts b "
        "JOIN v_bank_balances v ON v.id = b.id ORDER BY b.is_active DESC, b.name")).mappings().all()
    return render_template("settings/banks.html", rows=rows, tab="banks")


@bp.route("/banks/new", methods=["GET", "POST"])
@bp.route("/banks/<uuid:bank_id>", methods=["GET", "POST"])
def bank_form(bank_id: uuid.UUID | None = None):
    bank = db.session.get(BankAccount, bank_id) if bank_id else None
    if bank_id and bank is None:
        abort(404)
    form = BankForm(obj=bank)
    if request.method == "GET":
        form.account_no.data = form.account_no_confirm.data = ""
    if form.validate_on_submit():
        try:
            md.save_bank(bank, form.data, current_user, form.account_no.data or None)
        except md.SettingsError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Bank account saved.", "success")
            return redirect(url_for("settings.banks"))
    locked = bank is not None and md.bank_has_transactions(bank)
    return render_template("settings/bank_form.html", form=form, bank=bank, balance_locked=locked, tab="banks")


# ------------------------------------------------------------------ lists

def _list_forms():
    opt = OptionForm(prefix="opt")
    opt.list_code.choices = list(md.LIST_LABELS.items())
    return opt, CategoryForm(prefix="cat"), TaxRateForm(prefix="tax"), SkillForm(prefix="skill")


@bp.get("/lists")
def lists():
    options = {code: db.session.scalars(select(MasterOption).where(MasterOption.list_code == code)
                                        .order_by(MasterOption.is_active.desc(), MasterOption.sort_order)).all()
               for code in md.LIST_LABELS}
    cats = db.session.scalars(select(FinanceCategory).order_by(FinanceCategory.direction.desc(),
                                                               FinanceCategory.is_active.desc(),
                                                               FinanceCategory.name)).all()
    taxes = db.session.scalars(select(TaxRate).order_by(TaxRate.rate)).all()
    skills = db.session.scalars(select(Skill).order_by(Skill.category, Skill.name)).all()
    opt, cat, tax, skill = _list_forms()
    return render_template("settings/lists.html", options=options, labels=md.LIST_LABELS, cats=cats, taxes=taxes,
                           skills=skills, opt_form=opt, cat_form=cat, tax_form=tax, skill_form=skill,
                           empty=EmptyForm(), tab="lists")


@bp.post("/lists/add/<kind>")
def lists_add(kind: str):
    opt, cat, tax, skill = _list_forms()
    try:
        if kind == "option" and opt.validate_on_submit():
            md.add_option(opt.list_code.data, opt.label.data, current_user)
        elif kind == "category" and cat.validate_on_submit():
            md.add_category(cat.direction.data, cat.name.data, cat.is_operating.data, current_user)
        elif kind == "tax" and tax.validate_on_submit():
            md.add_tax_rate(tax.name.data, tax.rate.data, current_user)
        elif kind == "skill" and skill.validate_on_submit():
            md.add_skill(skill.name.data, skill.category.data, current_user)
        else:
            flash("Please fill in the required fields.", "error")
            return redirect(url_for("settings.lists", _anchor=kind))
    except md.SettingsError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        db.session.commit()
        flash("Added.", "success")
    return redirect(url_for("settings.lists", _anchor=kind))


_TOGGLE = {"option": (MasterOption, "master_option"), "category": (FinanceCategory, "finance_category"),
           "tax": (TaxRate, "tax_rate")}


@bp.post("/lists/toggle/<kind>/<uuid:obj_id>")
def lists_toggle(kind: str, obj_id: uuid.UUID):
    if kind not in _TOGGLE or not EmptyForm().validate_on_submit():
        abort(400)
    model, etype = _TOGGLE[kind]
    try:
        obj = md.toggle(model, obj_id, current_user, etype)
    except md.SettingsError:
        abort(404)
    db.session.commit()
    flash(f"{'Enabled' if obj.is_active else 'Disabled'}.", "success")
    return redirect(url_for("settings.lists", _anchor=kind))


# ------------------------------------------------------------------ number series

@bp.get("/numbering")
def numbering():
    rows = md.series_rows()
    forms = {}
    for r in rows:
        f = SeriesForm(prefix=f"s-{r['series'].code}")
        f.prefix.data, f.seq_width.data = r["series"].prefix, r["series"].seq_width
        forms[r["series"].code] = f
    return render_template("settings/numbering.html", rows=rows, forms=forms, tab="numbering")


@bp.post("/numbering/<code>")
def numbering_update(code: str):
    form = SeriesForm(prefix=f"s-{code}")
    if form.validate_on_submit():
        try:
            md.update_series(code, form.prefix.data, form.seq_width.data, form.start_after.data, current_user)
        except md.SettingsError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(f"Number series {code} updated.", "success")
    else:
        flash("Check the prefix and digits.", "error")
    return redirect(url_for("settings.numbering"))
