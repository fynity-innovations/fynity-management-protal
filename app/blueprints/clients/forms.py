from flask_wtf import FlaskForm
from wtforms import BooleanField, DateField, DateTimeLocalField, EmailField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Email, Length, Optional

from app.utils.india import STATE_CHOICES, gstin_validator, pan_validator, pincode_validator

ORG_TYPES = [("college", "College"), ("university", "University"), ("company", "Company"),
             ("government", "Government / PSU"), ("ngo", "NGO / Trust"), ("individual", "Individual"),
             ("other", "Other")]
CONTACT_ROLES = [("principal", "Principal"), ("placement_officer", "Placement officer / TPO"),
                 ("coordinator", "Coordinator"), ("hod", "Head of department"), ("accounts", "Accounts"),
                 ("director", "Director / Officer"), ("other", "Other")]
INTERACTION_KINDS = [("call", "Call"), ("meeting", "Meeting"), ("email", "Email"), ("visit", "Visit"), ("other", "Other")]


class ClientForm(FlaskForm):
    name = StringField("Name", validators=[DataRequired(), Length(max=200)])
    org_type = SelectField("Type", choices=ORG_TYPES)
    website = StringField("Website", validators=[Optional(), Length(max=200)])
    email = EmailField("Email", validators=[Optional(), Email(), Length(max=254)])
    phone = StringField("Phone", validators=[Optional(), Length(max=20)])
    alt_phone = StringField("Alternate phone", validators=[Optional(), Length(max=20)])
    address_line1 = StringField("Address line 1", validators=[Optional(), Length(max=200)])
    address_line2 = StringField("Address line 2", validators=[Optional(), Length(max=200)])
    city = StringField("City / district", validators=[Optional(), Length(max=80)])
    state_code = SelectField("State", choices=STATE_CHOICES, validators=[Optional()])
    pincode = StringField("PIN code", validators=[pincode_validator])
    gstin = StringField("GSTIN", validators=[gstin_validator], description="If registered. Sets the state automatically.")
    pan = StringField("PAN", validators=[pan_validator])
    notes = TextAreaField("Notes", validators=[Optional(), Length(max=2000)])
    confirm_not_duplicate = BooleanField("This is a different organisation — create it anyway")


class ContactForm(FlaskForm):
    name = StringField("Name", validators=[DataRequired(), Length(max=120)])
    designation = StringField("Designation", validators=[Optional(), Length(max=120)])
    contact_role = SelectField("Role", choices=CONTACT_ROLES)
    email = EmailField("Email", validators=[Optional(), Email(), Length(max=254)])
    phone = StringField("Phone", validators=[Optional(), Length(max=20)])
    alt_phone = StringField("Alternate phone", validators=[Optional(), Length(max=20)])
    is_primary = BooleanField("Primary contact")
    notes = TextAreaField("Notes", validators=[Optional(), Length(max=1000)])


class InteractionForm(FlaskForm):
    kind = SelectField("Type", choices=INTERACTION_KINDS)
    occurred_at = DateTimeLocalField("When", format="%Y-%m-%dT%H:%M", validators=[DataRequired()])
    contact_id = SelectField("With", choices=[], validators=[Optional()])
    engagement_id = SelectField("About", choices=[], validators=[Optional()])
    summary = TextAreaField("Summary", validators=[DataRequired(), Length(max=2000)])
    next_follow_up = DateField("Follow up on", validators=[Optional()])


class VendorForm(FlaskForm):
    name = StringField("Name", validators=[DataRequired(), Length(max=200)])
    email = EmailField("Email", validators=[Optional(), Email(), Length(max=254)])
    phone = StringField("Phone", validators=[Optional(), Length(max=20)])
    address = TextAreaField("Address", validators=[Optional(), Length(max=400)])
    gstin = StringField("GSTIN", validators=[gstin_validator])
    pan = StringField("PAN", validators=[pan_validator])
    notes = TextAreaField("Notes", validators=[Optional(), Length(max=2000)])
    confirm_not_duplicate = BooleanField("This is a different supplier — create it anyway")
