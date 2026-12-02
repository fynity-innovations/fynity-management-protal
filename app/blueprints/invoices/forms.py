from flask_wtf import FlaskForm
from flask_wtf.file import FileField
from wtforms import (DateField, DecimalField, EmailField, FieldList, Form, FormField, SelectField, StringField,
                     TextAreaField, BooleanField)
from wtforms.validators import DataRequired, Email, Length, NumberRange, Optional

from app.utils.india import STATE_CHOICES, gstin_validator

LAYOUTS = [("workshop", "Workshop (sections × fee per student)"), ("instalment", "Instalment of a contract"),
           ("itemized", "Line items")]


class LineForm(Form):
    description = StringField("Description", validators=[Optional(), Length(max=300)])
    quantity = DecimalField("Qty", places=3, validators=[Optional(), NumberRange(min=0.001)])
    rate = DecimalField("Rate (₹)", places=2, validators=[Optional(), NumberRange(min=0)])


class InvoiceForm(FlaskForm):
    client_id = SelectField("Client", choices=[], validators=[Optional()])
    layout = SelectField("Layout", choices=LAYOUTS)
    invoice_date = DateField("Invoice date", validators=[DataRequired()])
    due_date = DateField("Due date", validators=[Optional()])
    reference_no = StringField("Client PO / work order no.", validators=[Optional(), Length(max=80)])

    bill_to_attention = StringField("Attention line", validators=[Optional(), Length(max=120)],
                                    description="e.g. “Accounts Department”")
    bill_to_name = StringField("Billed to", validators=[DataRequired(), Length(max=200)])
    bill_to_contact = StringField("Contact person", validators=[Optional(), Length(max=160)])
    bill_to_address = TextAreaField("Address", validators=[Optional(), Length(max=500)])
    bill_to_email = EmailField("Email", validators=[Optional(), Email(), Length(max=254)])
    bill_to_phone = StringField("Phone", validators=[Optional(), Length(max=40)])
    bill_to_gstin = StringField("Client GSTIN", validators=[gstin_validator])
    bill_to_state_code = SelectField("Client state", choices=STATE_CHOICES, validators=[Optional()])
    place_of_supply = SelectField("Place of supply", choices=STATE_CHOICES, validators=[Optional()],
                                  description="Decides CGST+SGST (same state) or IGST.")

    fee_per_student = DecimalField("Fee per student (₹)", places=2, validators=[Optional(), NumberRange(min=0)])
    domain = StringField("Domain line", validators=[Optional(), Length(max=200)],
                         description="Shown as “Program Domain” — e.g. MERN Stack development with AI")
    instalment_label = StringField("Instalment label", validators=[Optional(), Length(max=120)],
                                   description="e.g. First Instalment Payment")
    lines = FieldList(FormField(LineForm), min_entries=6, max_entries=30)

    tax_rate_id = SelectField("GST", choices=[], validators=[Optional()])
    discount = DecimalField("Discount (₹)", places=2, default=0, validators=[Optional(), NumberRange(min=0)])
    bank_account_id = SelectField("Bank details printed", choices=[])
    notes = TextAreaField("Notes on invoice", validators=[Optional(), Length(max=1000)])
    terms = TextAreaField("Terms", validators=[Optional(), Length(max=1000)])


class CancelForm(FlaskForm):
    reason = TextAreaField("Reason for cancelling", validators=[DataRequired(), Length(max=500)])


class EmailInvoiceForm(FlaskForm):
    to = EmailField("To", validators=[DataRequired(), Email(), Length(max=254)])
    cc = EmailField("Cc", validators=[Optional(), Email(), Length(max=254)])
    subject = StringField("Subject", validators=[DataRequired(), Length(max=200)])
    message = TextAreaField("Message", validators=[DataRequired(), Length(max=2000)])


class ImportForm(FlaskForm):
    file = FileField("CSV file")
    confirm = BooleanField("I've checked the preview — import these invoices")
