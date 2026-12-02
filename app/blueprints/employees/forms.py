from flask_wtf import FlaskForm
from flask_wtf.file import FileField
from wtforms import (BooleanField, DateField, DecimalField, EmailField, IntegerField, PasswordField, SelectField,
                     StringField, TextAreaField)
from wtforms.validators import DataRequired, Email, Length, NumberRange, Optional, ValidationError

from app.services.people import EMPLOYEE_TYPES, MOBILE_RE
from app.utils.india import ifsc_validator, pan_validator
from app.utils.validators import allowed_email, letters_only, normalize_phone

GENDERS = [("", "— Select —"), ("female", "Female"), ("male", "Male"), ("other", "Other"),
           ("prefer_not", "Prefer not to say")]
BLOOD = [("", "— Select —")] + [(b, b) for b in ("A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-")]
EMPLOYMENT_TYPES = [("", "—"), ("full_time", "Full-time"), ("part_time", "Part-time"), ("contract", "Contract"),
                    ("freelance", "Freelance"), ("internship", "Internship")]
STATUSES = [("active", "Active"), ("inactive", "Inactive"), ("resigned", "Resigned"), ("terminated", "Terminated")]
DOC_CATEGORIES = [("resume", "Resume"), ("certificate", "Certificate"), ("offer_letter", "Offer / appointment letter"),
                  ("aadhaar_front", "Aadhaar (front)"), ("aadhaar_back", "Aadhaar (back)"), ("pan_card", "PAN card"),
                  ("photo", "Photo"), ("agreement", "Agreement (signed copy)"), ("other", "Other")]
RESTRICTED_DOCS = {"aadhaar_front", "aadhaar_back", "pan_card"}
MOBILE_ATTRS = {"inputmode": "numeric", "maxlength": "10", "pattern": "[6-9][0-9]{9}", "placeholder": "10-digit mobile",
                "data-phone": "1", "data-digits": "1"}


def mobile10(form, field):
    """Mobile numbers: exactly 10 digits (spaces ignored)."""
    v = normalize_phone(field.data)
    if v and not MOBILE_RE.match(v):
        raise ValidationError("Enter exactly 10 digits.")
    field.data = v


class StartForm(FlaskForm):
    email = EmailField("Your email", validators=[DataRequired(), Email(), Length(max=254), allowed_email])


class OtpForm(FlaskForm):
    code = StringField("6-digit code", validators=[DataRequired(), Length(min=6, max=6)])


class ApplicationForm(FlaskForm):
    # personal
    full_name = StringField("Full name (as per Aadhaar)", validators=[Optional(), Length(max=120), letters_only])
    phone = StringField("Mobile number", validators=[Optional(), mobile10], render_kw=MOBILE_ATTRS)
    alt_phone = StringField("Alternate mobile", validators=[Optional(), mobile10], render_kw=MOBILE_ATTRS)
    date_of_birth = DateField("Date of birth", validators=[Optional()])
    gender = SelectField("Gender", choices=GENDERS, validators=[Optional()])
    blood_group = SelectField("Blood group", choices=BLOOD, validators=[Optional()])
    current_address = TextAreaField("Current address", validators=[Optional(), Length(max=500)])
    same_address = BooleanField("Permanent address is same as current address")
    permanent_address = TextAreaField("Permanent address", validators=[Optional(), Length(max=500)])
    # emergency
    emergency_name = StringField("Contact name", validators=[Optional(), Length(max=120), letters_only])
    emergency_relationship = StringField("Relationship", validators=[Optional(), Length(max=40)])
    emergency_phone = StringField("Mobile number", validators=[Optional(), mobile10], render_kw=MOBILE_ATTRS)
    emergency_address = StringField("Address", validators=[Optional(), Length(max=300)])
    # identity (encrypted)
    aadhaar = StringField("Aadhaar number", validators=[Optional(), Length(max=14)])
    pan = StringField("PAN", validators=[pan_validator])
    # bank (encrypted)
    bank_holder = StringField("Account holder name", validators=[Optional(), Length(max=120), letters_only])
    bank_name = StringField("Bank name", validators=[Optional(), Length(max=80)])
    bank_branch = StringField("Branch", validators=[Optional(), Length(max=80)])
    account_no = PasswordField("Account number", validators=[Optional(), Length(max=20)])
    account_no_confirm = PasswordField("Re-enter account number", validators=[Optional(), Length(max=20)])
    ifsc = StringField("IFSC code", validators=[ifsc_validator])
    # professional
    previous_role = StringField("Previous role & designation", validators=[Optional(), Length(max=120)],
                                description="e.g. Python Trainer at ABC Academy. Freshers: write “Fresher”.")
    previous_company = StringField("Previous company / institution", validators=[Optional(), Length(max=120)],
                                   description="Freshers: your college name.")
    experience_years = DecimalField("Total experience (years)", places=1,
                                    validators=[Optional(), NumberRange(min=0, max=60)])
    technical_skills = StringField("Technical skills", validators=[Optional(), Length(max=400)],
                                   description="Comma-separated, e.g. Python, React, SQL")
    soft_skills = StringField("Soft skills", validators=[Optional(), Length(max=300)],
                              description="Comma-separated, e.g. Communication, Teamwork")
    linkedin_url = StringField("LinkedIn profile", validators=[Optional(), Length(max=200)])
    github_url = StringField("GitHub (if any)", validators=[Optional(), Length(max=200)])
    portfolio_url = StringField("Portfolio (if any)", validators=[Optional(), Length(max=200)])
    # documents
    photo = FileField("Profile photo")
    aadhaar_front = FileField("Aadhaar (front)")
    aadhaar_back = FileField("Aadhaar (back)")
    pan_card = FileField("PAN card")
    resume = FileField("Resume (PDF)")
    declaration = BooleanField("I confirm the information above is correct and consent to Fynity Innovations "
                               "storing it securely for employment purposes.")

    def validate_account_no_confirm(self, field):
        if (self.account_no.data or "") != (field.data or ""):
            raise ValidationError("The two account numbers don't match.")

    def validate_aadhaar(self, field):
        v = (field.data or "").replace(" ", "")
        if v and (not v.isdigit() or len(v) != 12):
            raise ValidationError("Aadhaar must be 12 digits.")

    def apply_same_address(self):
        if self.same_address.data:
            self.permanent_address.data = self.current_address.data


# Education rows edu0..edu2 (row 0 = highest qualification, mandatory)
for _i in range(3):
    setattr(ApplicationForm, f"edu{_i}_degree", StringField("Degree / course", validators=[Optional(), Length(max=80)]))
    setattr(ApplicationForm, f"edu{_i}_specialization", StringField("Specialisation", validators=[Optional(), Length(max=80)]))
    setattr(ApplicationForm, f"edu{_i}_college", StringField("College", validators=[Optional(), Length(max=150)]))
    setattr(ApplicationForm, f"edu{_i}_university", StringField("University / board", validators=[Optional(), Length(max=150)]))
    setattr(ApplicationForm, f"edu{_i}_year", IntegerField("Passing year", validators=[Optional(), NumberRange(min=1970, max=2100)]))
    setattr(ApplicationForm, f"edu{_i}_score", DecimalField("CGPA / %", places=2, validators=[Optional(), NumberRange(min=0, max=100)]))
    setattr(ApplicationForm, f"edu{_i}_score_type", SelectField("Score type", choices=[("", "— Select —"), ("cgpa", "CGPA"), ("percentage", "Percentage")], validators=[Optional()]))

FILE_FIELDS = {"photo": "photo", "aadhaar_front": "aadhaar_front", "aadhaar_back": "aadhaar_back",
               "pan_card": "pan_card", "resume": "resume"}
NOT_STORED = {"csrf_token", "account_no_confirm", *FILE_FIELDS}
_NOT_REQUIRED = {"csrf_token", "account_no_confirm", "same_address", "declaration", "github_url", "portfolio_url",
                 *FILE_FIELDS} | {f"edu{i}_{k}" for i in (1, 2) for k in
                                  ("degree", "specialization", "college", "university", "year", "score", "score_type")}


def missing_required(form: ApplicationForm, keep_existing: set[str] = frozenset()) -> list[str]:
    """Labels of mandatory fields left empty. `keep_existing` = fields with a saved value (e.g. account number)."""
    out = []
    for f in form:
        if f.name in _NOT_REQUIRED or f.name in keep_existing:
            continue
        if f.name == "permanent_address" and form.same_address.data:
            continue
        if f.data is None or (isinstance(f.data, str) and not f.data.strip()):
            label = f.label.text
            if f.name.startswith("edu0_"):
                label = f"Highest qualification – {label}"
            elif f.name.startswith("emergency_"):
                label = f"Emergency contact – {label}"
            out.append(label)
    return out


class InviteForm(FlaskForm):
    full_name = StringField("Full name", validators=[DataRequired(), Length(max=120), letters_only])
    email = EmailField("Email", validators=[DataRequired(), Email(), Length(max=254), allowed_email])
    max_uses = IntegerField("How many people can use it", default=1, validators=[Optional(), NumberRange(min=1, max=100)])
    days = IntegerField("Valid for (days)", default=7, validators=[DataRequired(), NumberRange(min=1, max=60)])


class ApproveForm(FlaskForm):
    employee_type = SelectField("Role", choices=EMPLOYEE_TYPES, default="trainer")
    designation = SelectField("Designation", choices=[], validate_choice=False)
    department = SelectField("Department", choices=[], validate_choice=False)
    employment_type = SelectField("Employment type", choices=EMPLOYMENT_TYPES)
    joining_date = DateField("Joining / start date", validators=[DataRequired()])
    expected_end_date = DateField("Expected end date", validators=[Optional()],
                                  description="Contract / training end. Leave blank if open-ended.")
    work_location = StringField("Work location", validators=[Optional(), Length(max=200)])
    create_login = BooleanField("Create portal login and email a password set-up link", default=True)


class RejectForm(FlaskForm):
    reason = TextAreaField("Reason (kept internally)", validators=[DataRequired(), Length(max=500)])


class AdminEmployeeForm(ApplicationForm):
    """Admin adds / edits an employee or trainer with every detail (same fields as registration + work terms)."""
    email = EmailField("Email", validators=[DataRequired(), Email(), Length(max=254), allowed_email])
    employee_type = SelectField("Role", choices=EMPLOYEE_TYPES + [("founder", "Founder")], default="trainer")
    designation = SelectField("Designation", choices=[], validate_choice=False)
    department = SelectField("Department", choices=[], validate_choice=False)
    employment_type = SelectField("Employment type", choices=EMPLOYMENT_TYPES)
    work_location = StringField("Work location", validators=[Optional(), Length(max=200)])
    joining_date = DateField("Joining / start date", validators=[Optional()])
    expected_end_date = DateField("Expected end date", validators=[Optional()])
    create_login = BooleanField("Create portal login and email a password set-up link", default=True)


class EmploymentForm(FlaskForm):
    employee_type = SelectField("Role", choices=EMPLOYEE_TYPES + [("founder", "Founder")], validate_choice=False)
    designation = SelectField("Designation", choices=[], validate_choice=False)
    department = SelectField("Department", choices=[], validate_choice=False)
    employment_type = SelectField("Employment type", choices=EMPLOYMENT_TYPES)
    work_location = StringField("Work location (printed on payslips)", validators=[Optional(), Length(max=200)])
    joining_date = DateField("Joining / start date", validators=[Optional()])
    expected_end_date = DateField("Expected end date", validators=[Optional()])
    reporting_manager_id = SelectField("Reports to", choices=[], validate_choice=False)
    status = SelectField("Status", choices=STATUSES)
    exit_date = DateField("Exit date", validators=[Optional()])
    exit_reason = StringField("Exit reason", validators=[Optional(), Length(max=300)])
    effective_date = DateField("Effective from", validators=[DataRequired()])
    reason = StringField("Reason / note", validators=[Optional(), Length(max=300)])


class DocumentForm(FlaskForm):
    category = SelectField("Document", choices=DOC_CATEGORIES)
    file = FileField("File (PDF or image)")


class PhotoForm(FlaskForm):
    photo = FileField("New profile photo")


class MyProfileForm(FlaskForm):
    phone = StringField("Mobile", validators=[Optional(), mobile10])
    alt_phone = StringField("Alternate mobile", validators=[Optional(), mobile10])
    current_address = TextAreaField("Current address", validators=[Optional(), Length(max=500)])
    github_url = StringField("GitHub", validators=[Optional(), Length(max=200)])
    linkedin_url = StringField("LinkedIn", validators=[Optional(), Length(max=200)])
    portfolio_url = StringField("Portfolio", validators=[Optional(), Length(max=200)])
