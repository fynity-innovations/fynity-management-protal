"""Company settings, bank accounts, editable lists and number series. Every change is audited."""
from __future__ import annotations

import re
from decimal import Decimal

from sqlalchemy import func, select, update

from app.extensions import db
from app.models import (BankAccount, CompanySettings, DocumentSequence, FinanceCategory, MasterOption, NumberSeries,
                        Skill, TaxRate, Transaction)
from app.security.crypto import decrypt, encrypt, last4
from app.services import audit
from app.utils.india import state_name


class SettingsError(ValueError):
    pass


def _slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:60]


# ------------------------------------------------------------------ company

COMPANY_FIELDS = ["legal_name", "display_name", "address_line1", "address_line2", "city", "state", "state_code",
                  "pincode", "email", "secondary_email", "accounts_email", "phone", "website", "pan", "gstin",
                  "llpin", "signatory_name", "signatory_designation", "fy_start_month", "invoice_terms",
                  "invoice_footer", "logo_file_id", "signature_file_id"]


def company() -> CompanySettings:
    c = db.session.get(CompanySettings, 1)
    if c is None:
        raise SettingsError("Company settings missing — run `flask seed`.")
    return c


def update_company(data: dict, actor) -> None:
    c = company()
    before = audit.snapshot(c, COMPANY_FIELDS)
    for key, value in data.items():
        if key in COMPANY_FIELDS:
            setattr(c, key, (value.strip() or None) if isinstance(value, str) else value)
    c.state = state_name(c.state_code) or c.state
    c.updated_by = actor.id
    old, new = audit.changes(before, audit.snapshot(c, COMPANY_FIELDS))
    if new:
        audit.record("update", "company_settings", None, module="settings", old=old, new=new, actor=actor)


# ------------------------------------------------------------------ bank accounts

BANK_FIELDS = ["name", "kind", "bank_name", "branch", "account_last4", "ifsc", "upi_id", "opening_balance",
               "opening_date", "show_on_invoice", "is_active"]


def bank_has_transactions(bank: BankAccount) -> bool:
    return bool(db.session.scalar(select(func.count()).select_from(Transaction)
                                  .where(Transaction.bank_account_id == bank.id)))


def save_bank(bank: BankAccount | None, data: dict, actor, account_no: str | None) -> BankAccount:
    creating = bank is None
    if creating:
        bank = BankAccount(created_by=actor.id)
        db.session.add(bank)
        before = {}
    else:
        before = audit.snapshot(bank, BANK_FIELDS)
        if bank_has_transactions(bank) and (Decimal(str(data["opening_balance"])) != bank.opening_balance
                                            or data["opening_date"] != bank.opening_date):
            raise SettingsError("Opening balance and date can't change once transactions are recorded against "
                                "this account. Post an adjustment transaction instead.")
    for key in ["name", "kind", "bank_name", "branch", "ifsc", "upi_id", "opening_balance", "opening_date",
                "show_on_invoice", "is_active"]:
        value = data.get(key)
        if isinstance(value, str):
            value = value.strip() or (None if key != "name" else "")
        setattr(bank, key, value)
    if account_no:
        digits = account_no.replace(" ", "")
        bank.account_no_enc, bank.account_last4 = encrypt(digits), last4(digits)
    if bank.kind == "bank" and not bank.account_no_enc:
        raise SettingsError("Enter the account number.")
    bank.updated_by = actor.id
    db.session.flush()
    if bank.show_on_invoice:            # one account printed on invoices
        db.session.execute(update(BankAccount).where(BankAccount.id != bank.id).values(show_on_invoice=False))
    after = audit.snapshot(bank, BANK_FIELDS)
    if creating:
        audit.record("create", "bank_account", bank.id, module="settings", new=after, actor=actor)
    else:
        old, new = audit.changes(before, after)
        if account_no:
            new["account_number"] = "changed"
        if new:
            audit.record("update", "bank_account", bank.id, module="settings", old=old, new=new, actor=actor)
    return bank


def reveal_account_number(bank: BankAccount, actor) -> str | None:
    """Full number for printing on invoices / copying. Logged."""
    audit.record("view_sensitive", "bank_account", bank.id, module="settings", actor=actor,
                 reason="Viewed full account number")
    return decrypt(bank.account_no_enc)


# ------------------------------------------------------------------ editable lists

LIST_LABELS = {
    "designation": "Designations",
    "department": "Departments",
    "payment_method": "Payment methods",
    "engagement_category": "Project / workshop categories",
}


def add_option(list_code: str, label: str, actor) -> MasterOption:
    if list_code not in LIST_LABELS:
        raise SettingsError("Unknown list.")
    label = label.strip()
    code = _slug(label)
    if not code:
        raise SettingsError("Enter a name.")
    existing = db.session.scalar(select(MasterOption).where(MasterOption.list_code == list_code,
                                                            MasterOption.code == code))
    if existing:
        if existing.is_active:
            raise SettingsError(f"“{label}” is already in the list.")
        existing.is_active = True
        audit.record("reactivate", "master_option", existing.id, module="settings", actor=actor,
                     new={"list": list_code, "label": existing.label})
        return existing
    order = db.session.scalar(select(func.coalesce(func.max(MasterOption.sort_order), -1) + 1)
                              .where(MasterOption.list_code == list_code))
    opt = MasterOption(list_code=list_code, code=code, label=label, sort_order=order)
    db.session.add(opt)
    db.session.flush()
    audit.record("create", "master_option", opt.id, module="settings", actor=actor,
                 new={"list": list_code, "label": label})
    return opt


def toggle(model, obj_id, actor, entity_type: str):
    obj = db.session.get(model, obj_id)
    if obj is None:
        raise SettingsError("Not found.")
    obj.is_active = not obj.is_active
    audit.record("reactivate" if obj.is_active else "deactivate", entity_type, obj.id, module="settings",
                 actor=actor, new={"name": getattr(obj, "label", None) or getattr(obj, "name", None)})
    return obj


def add_category(direction: str, name: str, is_operating: bool, actor) -> FinanceCategory:
    code = _slug(name)
    if not code:
        raise SettingsError("Enter a name.")
    if db.session.scalar(select(FinanceCategory.id).where(FinanceCategory.code == code)):
        raise SettingsError(f"A category called “{name}” already exists.")
    cat = FinanceCategory(direction=direction, code=code, name=name.strip(), is_operating=is_operating)
    db.session.add(cat)
    db.session.flush()
    audit.record("create", "finance_category", cat.id, module="settings", actor=actor,
                 new={"direction": direction, "name": cat.name, "is_operating": is_operating})
    return cat


def add_tax_rate(name: str, rate: Decimal, actor) -> TaxRate:
    tr = TaxRate(name=name.strip(), rate=rate, is_exempt=rate == 0)
    db.session.add(tr)
    db.session.flush()
    audit.record("create", "tax_rate", tr.id, module="settings", actor=actor, new={"name": tr.name, "rate": rate})
    return tr


def add_skill(name: str, category: str | None, actor) -> Skill:
    name = name.strip()
    if db.session.scalar(select(Skill.id).where(func.lower(Skill.name) == name.lower())):
        raise SettingsError(f"“{name}” is already in the skills list.")
    sk = Skill(name=name, category=(category or "").strip() or None)
    db.session.add(sk)
    db.session.flush()
    audit.record("create", "skill", sk.id, module="settings", actor=actor, new={"name": name})
    return sk


# ------------------------------------------------------------------ number series

def series_rows() -> list[dict]:
    from app.services.numbering import format_number
    order = ["INV_WORKSHOP", "INV_PROGRAM", "INV_PROJECT", "INV_EVENT", "INV_OTHER", "BILL", "PAYSLIP", "RECEIPT",
             "EXPENSE", "TXN", "EMPLOYEE", "CLIENT", "ENG_WORKSHOP", "ENG_PROGRAM", "ENG_PROJECT", "ENG_EVENT"]
    rank = {c: i for i, c in enumerate(order)}
    rows = []
    for s in sorted(db.session.scalars(select(NumberSeries)), key=lambda s: (rank.get(s.code, 99), s.code)):
        last = db.session.scalar(select(func.max(DocumentSequence.last_value))
                                 .where(DocumentSequence.series_code == s.code)) or 0
        rows.append({"series": s, "last": last, "next": format_number(s, last + 1)})
    return rows


def update_series(code: str, prefix: str, seq_width: int, start_after: int | None, actor) -> None:
    """Prefix/width are editable; the counter can only move forward."""
    from app.services.numbering import ensure_at_least
    s = db.session.get(NumberSeries, code)
    if s is None:
        raise SettingsError("Unknown series.")
    prefix = prefix.strip()
    if not re.fullmatch(r"[A-Za-z0-9\-/]{1,16}", prefix):
        raise SettingsError("Prefix: 1–16 letters, digits, '-' or '/'.")
    if not 1 <= seq_width <= 6:
        raise SettingsError("Digits must be between 1 and 6.")
    if start_after is not None and s.period_format:
        raise SettingsError("This series restarts every period; set a starting number only on running series.")
    before = audit.snapshot(s, ["prefix", "seq_width"])
    current = db.session.scalar(select(DocumentSequence.last_value)
                                .where(DocumentSequence.series_code == code, DocumentSequence.period_key == "")) or 0
    if start_after is not None and start_after < current:
        raise SettingsError(f"The counter is already at {current}; it can't go back (numbers must stay unique).")
    s.prefix, s.seq_width = prefix, seq_width
    old, new = audit.changes(before, audit.snapshot(s, ["prefix", "seq_width"]))
    if start_after is not None and start_after > current:
        ensure_at_least(code, start_after)
        old["last_used"], new["last_used"] = current, start_after
    if new:
        audit.record("update", "number_series", None, module="settings", old=old, new=new, actor=actor,
                     refs={"series": code})
