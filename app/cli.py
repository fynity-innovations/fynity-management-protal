"""Flask CLI commands:  flask seed  |  flask next-number INV_WORKSHOP --dry-run"""
from __future__ import annotations

import os
import re

import click
from flask import Flask
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app import seed_data as S
from app.extensions import db


def _insert_missing(model, rows: list[dict], conflict_cols: list[str]) -> int:
    if not rows:
        return 0
    stmt = (insert(model).values(rows).on_conflict_do_nothing(index_elements=conflict_cols)
            .returning(*model.__table__.primary_key.columns))
    return len(db.session.execute(stmt).all())


def _normalize(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def run_seed(admins_spec: str | None = None) -> dict[str, int]:
    """Idempotent: inserts what's missing, never overwrites edits made in the portal."""
    from app.models import (BankAccount, CompanySettings, FinanceCategory, LeaveType, MasterOption, NumberSeries,
                            SalaryComponent, Skill, TaxRate, User)
    from app.security.crypto import encrypt, last4
    from app.services.numbering import ensure_at_least

    counts: dict[str, int] = {}
    counts["number_series"] = _insert_missing(NumberSeries, [
        dict(code=c, prefix=p, period_format=f, seq_width=w, description=d) for c, p, f, w, d in S.NUMBER_SERIES
    ], ["code"])
    for code, used in S.KNOWN_USED_SERIALS.items():
        ensure_at_least(code, used)

    counts["salary_components"] = _insert_missing(SalaryComponent, [
        dict(code=c, name=n, kind=k, is_statutory=st, sort_order=so, is_active=a)
        for c, n, k, st, so, a in S.SALARY_COMPONENTS
    ], ["code"])
    counts["finance_categories"] = _insert_missing(FinanceCategory, [
        dict(direction=d, code=c, name=n, is_operating=op) for d, c, n, op, _ in S.FINANCE_CATEGORIES
    ], ["code"])
    db.session.flush()
    ids = dict(db.session.execute(select(FinanceCategory.code, FinanceCategory.id)).all())
    for _, code, _, _, parent in S.FINANCE_CATEGORIES:
        if parent:
            cat = db.session.get(FinanceCategory, ids[code])
            if cat.parent_id is None:
                cat.parent_id = ids[parent]
    counts["master_options"] = _insert_missing(MasterOption, [
        dict(list_code=lst, code=_normalize(label).replace(" ", "_"), label=label, sort_order=i)
        for lst, labels in S.MASTER_OPTIONS.items() for i, label in enumerate(labels)
    ], ["list_code", "code"])
    counts["skills"] = _insert_missing(Skill, [dict(name=n, category=c) for n, c in S.SKILLS], ["name"])
    counts["leave_types"] = _insert_missing(LeaveType, [
        dict(code=c, name=n, annual_quota=q, is_paid=p) for c, n, q, p in S.LEAVE_TYPES
    ], ["code"])

    if not db.session.scalar(select(TaxRate.id).limit(1)):
        db.session.add_all(TaxRate(name=n, rate=r, is_exempt=e) for n, r, e in S.TAX_RATES)
        counts["tax_rates"] = len(S.TAX_RATES)

    counts["company_settings"] = _insert_missing(CompanySettings, [dict(id=1, **S.COMPANY)], ["id"])

    if not db.session.scalar(select(BankAccount.id).where(BankAccount.name == S.BANK_ACCOUNT["name"])):
        b = dict(S.BANK_ACCOUNT)
        acc = b.pop("account_no")
        db.session.add(BankAccount(account_no_enc=encrypt(acc), account_last4=last4(acc), **b))
        counts["bank_accounts"] = 1

    # Founder admins: equal rights, no super-admin. Created without a password (setup link in Step 2).
    spec = admins_spec if admins_spec is not None else os.environ.get("SEED_ADMINS", "")
    added = 0
    for entry in filter(None, (e.strip() for e in spec.split(","))):
        name, _, email = entry.partition(":")
        if not email:
            raise click.BadParameter(f"SEED_ADMINS entry {entry!r} must be Name:email")
        if not db.session.scalar(select(User.id).where(User.email == email.strip())):
            db.session.add(User(email=email.strip(), full_name=name.strip(), role="admin", status="pending_setup"))
            added += 1
    counts["admins"] = added

    db.session.commit()
    return counts


def register(app: Flask) -> None:
    @app.cli.command("seed")
    def seed_cmd():
        """Load reference data, company details, bank account and the founder admins."""
        counts = run_seed()
        for table, n in counts.items():
            click.echo(f"  {table:<20} +{n}")
        click.echo("Seed complete.")

    @app.cli.command("send-setup-link")
    @click.argument("email")
    def send_setup_link_cmd(email: str):
        """Email (and print) a password set-up/reset link for EMAIL — for first-time admin access."""
        from app.models import User
        from app.services.accounts import issue_password_link

        user = db.session.scalar(select(User).where(User.email == email))
        if user is None:
            raise click.ClickException(f"No user with email {email}")
        purpose = "password_setup" if user.status == "pending_setup" else "password_reset"
        with app.test_request_context(base_url=app.config["APP_BASE_URL"]):
            link = issue_password_link(user, purpose)
            db.session.commit()
        click.echo(f"{purpose.replace('_', ' ')} link for {user.full_name} (single use):\n{link}")

    @app.cli.command("send-reminders")
    def send_reminders_cmd():
        """Daily reminders (payments due, overdue invoices, workshops tomorrow, claims, payroll). Run once a day."""
        from app.services.reminders import run_daily

        with app.test_request_context(base_url=app.config["APP_BASE_URL"]):
            sent = run_daily()
            db.session.commit()
        for k, n in sent.items():
            click.echo(f"  {k:<20} {n}")

    @app.cli.command("next-number")
    @click.argument("series")
    @click.option("--dry-run", is_flag=True, help="Show the next number without using it up.")
    def next_number_cmd(series: str, dry_run: bool):
        """Allocate the next document number for SERIES (e.g. INV_WORKSHOP)."""
        from app.services.numbering import next_number

        number = next_number(series)
        if dry_run:
            db.session.rollback()
        else:
            db.session.commit()
        click.echo(number)
