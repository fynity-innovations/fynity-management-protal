from __future__ import annotations

import uuid

from flask_wtf import FlaskForm
from flask_wtf.file import FileField
from sqlalchemy import select
from wtforms import (BooleanField, DateField, DecimalField, HiddenField, IntegerField, SelectField,
                     SelectMultipleField, StringField, TextAreaField)
from wtforms.validators import DataRequired, InputRequired, Length, NumberRange, Optional

from app.extensions import db
from app.models import (BankAccount, Client, ClientContact, Employee, FinanceCategory, MasterOption, Skill, TaxRate,
                        WorkshopSection)
from app.services.engagements import STATUSES

DELIVERY = [("", "—"), ("offline", "Offline"), ("online", "Online"), ("hybrid", "Hybrid")]
ROLES = [("trainer", "Trainer"), ("coordinator", "Coordinator"), ("manager", "Project manager"), ("member", "Team member")]


# ------------------------------------------------------------------ choice helpers (DB-backed)

def option_choices(list_code: str, blank: str = "—") -> list[tuple[str, str]]:
    rows = db.session.scalars(select(MasterOption).where(MasterOption.list_code == list_code,
                                                         MasterOption.is_active.is_(True))
                              .order_by(MasterOption.sort_order)).all()
    return [("", blank)] + [(o.label, o.label) for o in rows]


def client_choices() -> list[tuple[str, str]]:
    rows = db.session.scalars(select(Client).where(Client.deleted_at.is_(None), Client.is_active.is_(True))
                              .order_by(Client.name)).all()
    return [("", "— Select client —")] + [(str(c.id), f"{c.name} ({c.client_code})") for c in rows]


def contact_choices() -> list[tuple[str, str, dict]]:
    rows = db.session.scalars(select(ClientContact).where(ClientContact.deleted_at.is_(None))
                              .order_by(ClientContact.name)).all()
    return [("", "—", {})] + [(str(c.id), f"{c.name}{' · ' + c.designation if c.designation else ''}",
                               {"data-client": str(c.client_id)}) for c in rows]


def employee_choices(blank: str = "—", trainers_first: bool = False) -> list[tuple[str, str]]:
    rows = db.session.scalars(select(Employee).where(Employee.deleted_at.is_(None), Employee.status == "active")
                              .order_by(Employee.full_name)).all()
    return [("", blank)] + [(str(e.id), f"{e.full_name} ({e.designation or e.employee_type})") for e in rows]


def bank_choices() -> list[tuple[str, str]]:
    rows = db.session.scalars(select(BankAccount).where(BankAccount.is_active.is_(True)).order_by(BankAccount.name)).all()
    return [(str(b.id), b.name + (f" ··{b.account_last4}" if b.account_last4 else "")) for b in rows]


EXPENSE_GROUPS = {"exp_project": "Project-related expenses", "exp_business": "Other business expenses"}


def expense_category_choices(with_blank: bool = False) -> dict:
    """Expense categories grouped under the two main categories (rendered as <optgroup>s)."""
    parents = {c.id: c for c in db.session.scalars(select(FinanceCategory).where(
        FinanceCategory.code.in_(tuple(EXPENSE_GROUPS))))}
    out: dict = {"": [("", "— Choose a category —")]} if with_blank else {}
    for pid, parent in sorted(parents.items(), key=lambda kv: kv[1].code != "exp_project"):
        rows = db.session.scalars(select(FinanceCategory).where(FinanceCategory.parent_id == pid,
                                                                FinanceCategory.is_active.is_(True))
                                  .order_by(FinanceCategory.name)).all()
        out[parent.name] = [(str(c.id), c.name) for c in rows]
    return out


def flat_choices(grouped: dict) -> list[tuple[str, str]]:
    return [(v, f"{g} · {l}" if g else l) for g, items in grouped.items() for v, l in items if v]


def category_choices(direction: str | None = None) -> list[tuple[str, str]]:
    stmt = select(FinanceCategory).where(FinanceCategory.is_active.is_(True),
                                         FinanceCategory.code.notin_(tuple(EXPENSE_GROUPS)))
    if direction:
        stmt = stmt.where(FinanceCategory.direction == direction)
    rows = db.session.scalars(stmt.order_by(FinanceCategory.direction, FinanceCategory.name)).all()
    if direction:
        return [(str(c.id), c.name) for c in rows]
    return [(str(c.id), f"{'In' if c.direction == 'credit' else 'Out'} · {c.name}") for c in rows]


def tax_choices() -> list[tuple[str, str]]:
    rows = db.session.scalars(select(TaxRate).where(TaxRate.is_active.is_(True)).order_by(TaxRate.rate)).all()
    return [("", "—")] + [(str(t.id), t.name) for t in rows]


def section_choices(eng_id: uuid.UUID) -> list[tuple[str, str]]:
    rows = db.session.scalars(select(WorkshopSection).where(WorkshopSection.engagement_id == eng_id,
                                                            WorkshopSection.deleted_at.is_(None))).all()
    return [("", "Whole engagement")] + [(str(s.id), s.title) for s in rows]


def skill_choices() -> list[tuple[str, str]]:
    return [(str(s.id), s.name) for s in db.session.scalars(select(Skill).order_by(Skill.name))]


# ------------------------------------------------------------------ forms

class EngagementForm(FlaskForm):
    title = StringField("Title", validators=[DataRequired(), Length(max=200)])
    description = TextAreaField("Description", validators=[Optional(), Length(max=4000)])
    category = SelectField("Category", choices=[], validate_choice=False)
    client_id = SelectField("Client", choices=[], validators=[Optional()])
    primary_contact_id = SelectField("Client contact", choices=[], validators=[Optional()], validate_choice=False)
    coordinator_id = SelectField("Coordinator (Fynity)", choices=[], validators=[Optional()])
    start_date = DateField("Start date", validators=[Optional()])
    end_date = DateField("End date", validators=[Optional()])
    actual_end_date = DateField("Actual completion date", validators=[Optional()])
    status = SelectField("Status", choices=STATUSES)
    delivery_mode = SelectField("Mode", choices=DELIVERY, validators=[Optional()])
    location = StringField("Location", validators=[Optional(), Length(max=200)])
    participant_count = IntegerField("Participants", validators=[Optional(), NumberRange(min=0)])
    contract_value = DecimalField("Contract value (₹)", places=2, default=0,
                                  validators=[InputRequired(message="Enter 0 if not agreed yet."), NumberRange(min=0)])
    per_student_cost = DecimalField("Fee per student (₹)", places=2, validators=[Optional(), NumberRange(min=0)])
    tax_rate_id = SelectField("Tax treatment", choices=[], validators=[Optional()])
    notes = TextAreaField("Internal notes", validators=[Optional(), Length(max=4000)])

    def load_choices(self):
        self.category.choices = option_choices("engagement_category")
        self.client_id.choices = client_choices()
        self.primary_contact_id.choices = contact_choices()      # options carry data-client for JS filtering
        self.coordinator_id.choices = employee_choices()
        self.tax_rate_id.choices = tax_choices()
        return self


class PhaseForm(FlaskForm):
    name = StringField("Phase name", validators=[DataRequired(), Length(max=120)])
    expected_amount = DecimalField("Expected amount (₹)", places=2, validators=[DataRequired(), NumberRange(min=0.01)])
    expected_date = DateField("Due date", validators=[Optional()])
    section_id = SelectField("Centre / section", choices=[("", "Whole engagement")], validators=[Optional()],
                             validate_choice=False, description="Which centre this instalment is for.")
    notes = TextAreaField("Notes", validators=[Optional(), Length(max=1000)])


class ReceiveForm(FlaskForm):
    amount = DecimalField("Amount received (₹)", places=2, validators=[DataRequired(), NumberRange(min=0.01)])
    received_date = DateField("Received on", validators=[DataRequired()])
    bank_account_id = SelectField("Credited to", choices=[])
    payment_method = SelectField("Payment method", choices=[], validators=[DataRequired()])
    reference_no = StringField("Reference (UTR / cheque / UPI ID)", validators=[Optional(), Length(max=80)])
    description = TextAreaField("Notes", validators=[Optional(), Length(max=500)])
    proof = FileField("Payment proof (PDF or image)")
    idempotency_key = HiddenField()
    confirm_duplicate_reference = BooleanField("Yes, this is a separate payment with the same reference")

    def load_choices(self):
        self.bank_account_id.choices = bank_choices()
        self.payment_method.choices = option_choices("payment_method", "— Select —")
        return self


class ReasonForm(FlaskForm):
    reason = TextAreaField("Reason", validators=[DataRequired(), Length(max=500)])


class SectionForm(FlaskForm):
    title = StringField("Section / topic", validators=[DataRequired(), Length(max=200)],
                        description="e.g. “Python and AI”")
    location = StringField("Location / campus address", validators=[Optional(), Length(max=200)])
    branch = StringField("Branch", validators=[Optional(), Length(max=60)], description="e.g. CSE, ECE, AIML")
    academic_year = StringField("Year", validators=[Optional(), Length(max=30)], description="e.g. III Year")
    student_count = IntegerField("Students", default=0, validators=[InputRequired(), NumberRange(min=0)])
    per_student_cost = DecimalField("Fee per student (₹)", places=2, validators=[Optional(), NumberRange(min=0)])
    budget = DecimalField("Section budget (₹)", places=2, validators=[Optional(), NumberRange(min=0)],
                          description="Leave blank to use students × fee.")
    trainer_id = SelectField("Trainer", choices=[], validators=[Optional()])
    trainer_fee = DecimalField("Trainer fee (₹)", places=2, validators=[Optional(), NumberRange(min=0)],
                               description="Agreed fee for this trainer here. Leave blank for salaried trainers.")
    start_date = DateField("Start", validators=[Optional()])
    end_date = DateField("End", validators=[Optional()])
    delivery_mode = SelectField("Mode", choices=DELIVERY, validators=[Optional()])
    status = SelectField("Status", choices=[s for s in STATUSES])
    skill_ids = SelectMultipleField("Skills covered", choices=[], validators=[Optional()])
    description = TextAreaField("Description", validators=[Optional(), Length(max=2000)])

    def load_choices(self):
        self.trainer_id.choices = employee_choices("— Not assigned —")
        self.skill_ids.choices = skill_choices()
        return self


class MemberForm(FlaskForm):
    employee_id = SelectField("Person", choices=[], validators=[DataRequired(message="Choose a person.")])
    role = SelectField("Role", choices=ROLES)
    section_id = SelectField("Section", choices=[], validators=[Optional()])
    responsibilities = StringField("Responsibilities", validators=[Optional(), Length(max=300)])
    agreed_fee = DecimalField("Agreed fee (₹)", places=2, validators=[Optional(), NumberRange(min=0)])


class UpdateForm(FlaskForm):
    progress_pct = IntegerField("Progress %", validators=[Optional(), NumberRange(min=0, max=100)])
    stage = StringField("Current stage", validators=[Optional(), Length(max=120)])
    description = TextAreaField("What happened", validators=[DataRequired(), Length(max=2000)])
    update_date = DateField("Date", validators=[Optional()])
