from flask_wtf import FlaskForm
from flask_wtf.file import FileField
from wtforms import (BooleanField, DateField, DecimalField, EmailField, IntegerField, PasswordField, SelectField,
                     StringField, TextAreaField)
from wtforms.validators import DataRequired, Email, InputRequired, Length, NumberRange, Optional, ValidationError

from app.utils.india import STATE_CHOICES, gstin_validator, ifsc_validator, pan_validator, pincode_validator

MONTHS = [(str(i), m) for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July",
                                              "August", "September", "October", "November", "December"], 1)]


class CompanyForm(FlaskForm):
    legal_name = StringField("Legal name", validators=[DataRequired(), Length(max=150)])
    display_name = StringField("Short name", validators=[Optional(), Length(max=60)])
    address_line1 = StringField("Address line 1", validators=[Optional(), Length(max=150)])
    address_line2 = StringField("Address line 2", validators=[Optional(), Length(max=150)])
    city = StringField("City / district", validators=[Optional(), Length(max=80)])
    state_code = SelectField("State", choices=STATE_CHOICES, validators=[Optional()])
    pincode = StringField("PIN code", validators=[pincode_validator])
    email = EmailField("Main email", validators=[Optional(), Email(), Length(max=254)])
    secondary_email = EmailField("Second email", validators=[Optional(), Email(), Length(max=254)])
    accounts_email = EmailField("Accounts email", validators=[Optional(), Email(), Length(max=254)])
    phone = StringField("Phone", validators=[Optional(), Length(max=20)])
    website = StringField("Website", validators=[Optional(), Length(max=120)])
    pan = StringField("PAN", validators=[pan_validator])
    gstin = StringField("GSTIN", validators=[gstin_validator])
    llpin = StringField("LLPIN", validators=[Optional(), Length(max=20)])
    signatory_name = StringField("Authorised signatory", validators=[Optional(), Length(max=100)])
    signatory_designation = StringField("Signatory designation", validators=[Optional(), Length(max=100)])
    fy_start_month = SelectField("Financial year starts in", choices=MONTHS, coerce=int)
    invoice_terms = TextAreaField("Default invoice terms", validators=[Optional(), Length(max=1000)])
    invoice_footer = TextAreaField("Invoice footer", validators=[Optional(), Length(max=300)])
    logo = FileField("Logo (PNG, JPG or WEBP, max 2 MB)")
    signature = FileField("Signature image (optional)")


class BankForm(FlaskForm):
    name = StringField("Display name", validators=[DataRequired(), Length(max=60)],
                       description="How it appears in lists, e.g. “HDFC Current”.")
    kind = SelectField("Type", choices=[("bank", "Bank account"), ("cash", "Cash in hand"), ("upi_wallet", "UPI / wallet")])
    bank_name = StringField("Bank", validators=[Optional(), Length(max=80)])
    branch = StringField("Branch", validators=[Optional(), Length(max=80)])
    account_no = PasswordField("Account number", validators=[Optional(), Length(max=30)])
    account_no_confirm = PasswordField("Re-enter account number", validators=[Optional(), Length(max=30)])
    ifsc = StringField("IFSC", validators=[ifsc_validator])
    upi_id = StringField("UPI ID", validators=[Optional(), Length(max=80)])
    opening_balance = DecimalField("Opening balance (₹)", places=2, default=0,
                                   validators=[InputRequired(message="Enter 0 if none.")])
    opening_date = DateField("Balance as on", validators=[DataRequired()])
    show_on_invoice = BooleanField("Print these bank details on invoices")
    is_active = BooleanField("Active", default=True)

    def validate_account_no_confirm(self, field):
        if (self.account_no.data or "") != (field.data or ""):
            raise ValidationError("The two account numbers don't match.")


class OptionForm(FlaskForm):
    list_code = SelectField("List", choices=[])
    label = StringField("Name", validators=[DataRequired(), Length(max=80)])


class CategoryForm(FlaskForm):
    direction = SelectField("Type", choices=[("debit", "Expense (money out)"), ("credit", "Income (money in)")])
    name = StringField("Name", validators=[DataRequired(), Length(max=80)])
    is_operating = BooleanField("Counts toward operating profit", default=True)


class TaxRateForm(FlaskForm):
    name = StringField("Name", validators=[DataRequired(), Length(max=60)])
    rate = DecimalField("Rate (%)", places=2, validators=[DataRequired(), NumberRange(min=0, max=100)])


class SkillForm(FlaskForm):
    name = StringField("Skill", validators=[DataRequired(), Length(max=60)])
    category = StringField("Group", validators=[Optional(), Length(max=40)])


class SeriesForm(FlaskForm):
    prefix = StringField("Prefix", validators=[DataRequired(), Length(max=16)])
    seq_width = IntegerField("Minimum digits", validators=[DataRequired(), NumberRange(min=1, max=6)])
    start_after = IntegerField("Last number already used", validators=[Optional(), NumberRange(min=0)])
