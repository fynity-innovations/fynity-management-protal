"""Employees / trainers: registration links, applications (email OTP), approval, profiles, employment changes.

PRD §11. Key guarantees:
  * registration links expire and have a use limit
  * the applicant proves their email with a one-time code
  * Aadhaar / PAN / bank details are encrypted the moment they arrive
  * approval is a single conditional UPDATE — if two admins approve together, exactly one succeeds
  * approval creates the employee, their login (password set-up link) and history in one transaction
"""
from __future__ import annotations

import json
import re
import secrets
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from flask import url_for
from sqlalchemy import func, select, update

from app.extensions import db
from app.models import (AuthToken, Employee, EmployeeApplication, EmployeeBankAccount, EmployeeEducation,
                        EmployeeEmergencyContact, EmployeeIdentity, EmployeeSkill, EmploymentHistory, FileLink,
                        RegistrationInvite, Skill, User)
from app.security.crypto import decrypt, encrypt, last4, mask_pan
from app.security.tokens import hash_token, new_token
from app.services import audit
from app.services.mailer import send_email
from app.services.numbering import next_number
from app.utils.dates import IST, today_ist

OTP_TTL = timedelta(minutes=10)
OTP_MAX_ATTEMPTS = 5
AADHAAR_RE = re.compile(r"^[2-9]\d{11}$")
MOBILE_RE = re.compile(r"^[6-9]\d{9}$")
EMPLOYEE_TYPES = [("employee", "Employee"), ("trainer", "Trainer"), ("consultant", "Consultant"), ("intern", "Intern")]
PUBLIC_SIGNUP = "signup"        # pseudo-token: /join/signup is the open "Sign up" link on the login page


class PeopleError(ValueError):
    pass


def _now():
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ invites

def create_invite(employee_type: str, actor, email: str | None = None, max_uses: int = 1,
                  days: int = 7, full_name: str | None = None) -> tuple[RegistrationInvite, str]:
    raw, digest = new_token()
    inv = RegistrationInvite(token_hash=digest, email=(email or "").strip().lower() or None,
                             full_name=(full_name or "").strip() or None,
                             employee_type=employee_type, max_uses=max(1, min(max_uses, 100)),
                             expires_at=_now() + timedelta(days=max(1, min(days, 60))), created_by=actor.id)
    db.session.add(inv)
    db.session.flush()
    audit.record("create_invite", "registration_invite", inv.id, module="employees", actor=actor,
                 new={"employee_type": employee_type, "email": inv.email, "max_uses": inv.max_uses,
                      "expires_at": inv.expires_at})
    return inv, raw


def new_employee_code() -> str:
    """Next free ID in the FYN1128xx series (FYN112801, FYN112802, ...). Codes already taken are skipped,
    and employees.employee_code is UNIQUE, so a duplicate can never be stored."""
    for _ in range(500):
        code = next_number("EMPLOYEE")
        if not db.session.scalar(select(Employee.id).where(Employee.employee_code == code)):
            return code
    raise PeopleError("Could not allocate an employee ID. Check Settings -> Numbering.")


class _PublicSignup:
    """Stands in for an invite when someone uses the open Sign up link."""
    id = None
    email = None
    employee_type = None
    is_public = True


def invite_from_token(raw: str):
    if raw == PUBLIC_SIGNUP:            # the open sign-up link is switched off: registration is by invitation only
        return None
    inv = db.session.scalar(select(RegistrationInvite).where(RegistrationInvite.token_hash == hash_token(raw)))
    if inv is None or inv.revoked_at or inv.expires_at <= _now() or inv.use_count >= inv.max_uses:
        return None
    return inv


def send_invite_email(inv: RegistrationInvite, link: str, actor):
    """The branded “complete your registration” email with the personal link."""
    from app.services import outbox
    name = inv.full_name or "there"
    first = name.split()[0] if inv.full_name else "there"
    c = outbox.company()
    org = c.display_name or c.legal_name
    message = (f"Dear {first},\n\n"
               f"Welcome to {org}! We are delighted to invite you to join our team.\n\n"
               "Please complete your registration using your personal link below. It takes about ten minutes — "
               "keep these handy: Aadhaar card (front and back), PAN card, bank account details, a passport-size "
               "photo and your resume (PDF).\n\n"
               "Your details are encrypted and used only for employment purposes. Once you submit, our team will "
               "review them and set up your Fynity Portal access — you'll receive an email to create your password.\n\n"
               "If you have any questions, simply reply to this email. We look forward to working with you!")
    return outbox.send(to=inv.email, subject=f"You're invited to join {org} — complete your registration",
                       message=message, kind="invite", actor=actor, badge="Invitation",
                       trigger="auto", category="employee_invite",
                       facts=[("Name", name), ("Registered email", inv.email),
                              ("Link valid until", f"{inv.expires_at.astimezone(IST):%d %b %Y}")],
                       button=("Start my registration", link))


def revoke_invite(inv: RegistrationInvite, actor) -> None:
    inv.revoked_at = _now()
    audit.record("revoke_invite", "registration_invite", inv.id, module="employees", actor=actor)


# ------------------------------------------------------------------ applicant: email + OTP

def start_application(invite, email: str) -> EmployeeApplication:
    email = email.strip().lower()
    if invite.email and invite.email != email:
        raise PeopleError("This link was created for a different email address.")
    if db.session.scalar(select(Employee.id).where(func.lower(Employee.email) == email)):
        raise PeopleError("An employee with this email already exists. Contact the Fynity team.")
    app_ = db.session.scalar(select(EmployeeApplication).where(
        func.lower(EmployeeApplication.email) == email,
        EmployeeApplication.status.in_(("draft", "pending_approval"))))
    if app_ is not None and app_.status == "pending_approval":
        raise PeopleError("An application with this email is already waiting for approval.")
    if app_ is None:
        app_ = EmployeeApplication(invite_id=invite.id, email=email, form_data={})
        db.session.add(app_)
        db.session.flush()
    send_otp(app_)
    return app_


def send_otp(app_: EmployeeApplication) -> None:
    recent = db.session.scalar(select(func.count()).select_from(AuthToken).where(
        AuthToken.email == app_.email, AuthToken.purpose == "email_otp",
        AuthToken.created_at > _now() - timedelta(minutes=15)))
    if recent >= 5:
        raise PeopleError("Too many codes requested. Wait 15 minutes and try again.")
    db.session.execute(update(AuthToken).where(AuthToken.email == app_.email, AuthToken.purpose == "email_otp",
                                               AuthToken.used_at.is_(None)).values(used_at=_now()))
    code = f"{secrets.randbelow(1_000_000):06d}"
    db.session.add(AuthToken(email=app_.email, purpose="email_otp", token_hash=hash_token(f"{app_.id}:{code}"),
                             expires_at=_now() + OTP_TTL))
    send_email(app_.email, "Your Fynity verification code", "otp", code=code, minutes=int(OTP_TTL.seconds / 60))


def verify_otp(app_: EmployeeApplication, code: str) -> bool:
    tok = db.session.scalar(select(AuthToken).where(AuthToken.email == app_.email, AuthToken.purpose == "email_otp",
                                                    AuthToken.used_at.is_(None))
                            .order_by(AuthToken.created_at.desc()).with_for_update())
    if tok is None or tok.expires_at <= _now():
        raise PeopleError("The code has expired. Request a new one.")
    if tok.attempts >= OTP_MAX_ATTEMPTS:
        raise PeopleError("Too many wrong attempts. Request a new code.")
    if tok.token_hash != hash_token(f"{app_.id}:{(code or '').strip()}"):
        tok.attempts += 1
        return False
    tok.used_at = _now()
    app_.email_verified_at = _now()
    return True


# ------------------------------------------------------------------ applicant: form

SENSITIVE_KEYS = ("aadhaar", "pan", "bank_holder", "bank_name", "bank_branch", "account_no", "ifsc")

# Everything on the registration form is mandatory except these (not everyone has them).
OPTIONAL_KEYS = {"github_url", "portfolio_url"} | {f"edu{i}_{k}" for i in (1, 2) for k in
                                                   ("degree", "specialization", "college", "university", "year",
                                                    "score", "score_type")}
REQUIRED_DOCS = {"photo": "Profile photo", "aadhaar_front": "Aadhaar (front)", "aadhaar_back": "Aadhaar (back)",
                 "pan_card": "PAN card", "resume": "Resume"}


def save_application(app_: EmployeeApplication, data: dict, submit: bool) -> None:
    if app_.status != "draft":
        raise PeopleError("This application has already been submitted.")
    if app_.email_verified_at is None:
        raise PeopleError("Verify your email first.")
    sensitive = {}
    for k in SENSITIVE_KEYS:
        v = (data.pop(k, None) or "").strip()
        sensitive[k] = v.upper().replace(" ", "") if k in ("aadhaar", "pan", "account_no", "ifsc") else v
    if sensitive["aadhaar"] and not AADHAAR_RE.match(sensitive["aadhaar"]):
        raise PeopleError("Aadhaar must be 12 digits.")
    clean = {k: (v.isoformat() if isinstance(v, date) else (str(v) if isinstance(v, Decimal) else v))
             for k, v in data.items()}
    app_.form_data = clean
    app_.sensitive_enc = encrypt(json.dumps(sensitive))
    if submit:
        if not data.get("declaration"):
            raise PeopleError("Please accept the declaration to submit.")
        app_.status = "pending_approval"
        app_.submitted_at = _now()
        app_.declaration_accepted_at = _now()
        if app_.invite_id:
            db.session.execute(update(RegistrationInvite).where(RegistrationInvite.id == app_.invite_id)
                               .values(use_count=RegistrationInvite.use_count + 1))
        audit.record("submit_application", "employee_application", app_.id, module="employees",
                     new={"email": app_.email, "name": clean.get("full_name")})
        from app.services.notify import notify_admins
        notify_admins("application_submitted", f"New registration: {clean.get('full_name') or app_.email}",
                      "An employee / trainer application is waiting for approval.",
                      link=url_for("employees.application", app_id=app_.id),
                      entity_type="employee_application", entity_id=app_.id)


def application_sensitive(app_: EmployeeApplication) -> dict:
    return json.loads(decrypt(app_.sensitive_enc) or "{}") if app_.sensitive_enc else {}


def attach_application_file(app_: EmployeeApplication, file, category: str) -> None:
    db.session.add(FileLink(file_id=file.id, entity_type="employee_application", entity_id=app_.id, category=category))


# ------------------------------------------------------------------ approval

def approve(app_id: uuid.UUID, actor, *, employee_type: str | None = None, designation: str | None,
            department: str | None, employment_type: str | None, joining_date: date | None,
            expected_end_date: date | None = None, work_location: str | None = None,
            create_login: bool = True) -> Employee:
    """Admin approval: assigns the role, start / expected end dates and the next employee ID (only now)."""
    if joining_date and expected_end_date and expected_end_date < joining_date:
        raise PeopleError("The expected end date is before the joining date.")
    # The one-winner guard: only a pending application flips to approved.
    won = db.session.execute(update(EmployeeApplication)
                             .where(EmployeeApplication.id == app_id, EmployeeApplication.status == "pending_approval")
                             .values(status="approved", reviewed_by=actor.id, reviewed_at=_now())
                             .returning(EmployeeApplication.id)).first()
    if won is None:
        raise PeopleError("This application was already reviewed (perhaps by another admin just now).")
    app_ = db.session.get(EmployeeApplication, app_id)
    db.session.refresh(app_)
    f = dict(app_.form_data or {})
    f["email"] = app_.email
    invite = db.session.get(RegistrationInvite, app_.invite_id) if app_.invite_id else None
    emp = build_employee(f, application_sensitive(app_), actor, employee_type=(
        employee_type or f.get("employee_type") or (invite.employee_type if invite else None) or "employee"),
        designation=designation, department=department, employment_type=employment_type,
        joining_date=joining_date, expected_end_date=expected_end_date, work_location=work_location)
    db.session.execute(update(FileLink).where(FileLink.entity_type == "employee_application",
                                              FileLink.entity_id == app_.id)
                       .values(entity_type="employee", entity_id=emp.id))
    _photo_from_links(emp)
    app_.employee_id = emp.id
    send_welcome(emp, actor)                     # before the password link, which should be the latest email
    if create_login:
        grant_login(emp, actor)
    audit.record("approve", "employee_application", app_.id, module="employees", actor=actor,
                 refs={"employee_code": emp.employee_code, "employee_id": emp.id})
    return emp


def send_welcome(emp: Employee, actor):
    """Automatic welcome email after approval (Settings → Automatic emails → Welcome on approval)."""
    from app.services import outbox
    from app.utils.params import absolute_url
    if not emp.email:
        return None
    subject, message = outbox.preset("welcome", employee=emp, name=emp.full_name)
    facts = [("Employee ID", emp.employee_code or "—")]
    if emp.designation:
        facts.append(("Role", emp.designation))
    if emp.joining_date:
        facts.append(("Start date", f"{emp.joining_date:%d-%m-%Y}"))
    return outbox.send(to=emp.email, subject=subject, message=message, kind="welcome", trigger="auto",
                       category="employee_welcome", facts=facts, actor=actor, employee_id=emp.id,
                       button=("Open the Fynity Portal", absolute_url("auth.login")))


def build_employee(f: dict, s: dict, actor, *, employee_type: str, designation: str | None, department: str | None,
                   employment_type: str | None, joining_date: date | None, expected_end_date: date | None,
                   work_location: str | None) -> Employee:
    """Create the employee + identity, bank, emergency contact, education, skills and the 'joined' history row.
    Shared by registration approval and the admin's own "Add employee" form."""
    email = (f.get("email") or "").strip().lower()
    if db.session.scalar(select(Employee.id).where(func.lower(Employee.email) == email)):
        raise PeopleError("An employee with this email already exists.")
    if joining_date and expected_end_date and expected_end_date < joining_date:
        raise PeopleError("The expected end date is before the joining date.")
    dob = f.get("date_of_birth")
    exp_years = f.get("experience_years")
    emp = Employee(employee_code=new_employee_code(), full_name=(f.get("full_name") or email).strip(),
                   name_as_aadhaar=(f.get("full_name") or "").strip() or None, email=email,
                   phone=f.get("phone") or None, alt_phone=f.get("alt_phone") or None,
                   date_of_birth=(date.fromisoformat(dob) if isinstance(dob, str) else dob) if dob else None,
                   gender=f.get("gender") or None, blood_group=f.get("blood_group") or None,
                   current_address=f.get("current_address") or None,
                   permanent_address=f.get("permanent_address") or None,
                   employee_type=employee_type, designation=designation or None, department=department or None,
                   employment_type=employment_type or None, work_location=work_location or None,
                   joining_date=joining_date or today_ist(), expected_end_date=expected_end_date,
                   experience_years=Decimal(str(exp_years)) if exp_years not in (None, "") else None,
                   previous_company=f.get("previous_company") or None,
                   previous_role=f.get("previous_role") or f.get("designation") or None,
                   github_url=f.get("github_url") or None, linkedin_url=f.get("linkedin_url") or None,
                   portfolio_url=f.get("portfolio_url") or None,
                   status="active", created_by=actor.id, updated_by=actor.id)
    db.session.add(emp)
    db.session.flush()
    save_sensitive(emp, s, actor)
    if f.get("emergency_name") and f.get("emergency_phone"):
        db.session.add(EmployeeEmergencyContact(employee_id=emp.id, name=f["emergency_name"],
                                                relationship=f.get("emergency_relationship"),
                                                phone=f["emergency_phone"], address=f.get("emergency_address")))
    _save_education(emp, f)
    _sync_skills(emp, f.get("technical_skills", ""), "technical")
    _sync_skills(emp, f.get("soft_skills", ""), "soft")
    db.session.add(EmploymentHistory(employee_id=emp.id, change_type="joined", effective_date=emp.joining_date,
                                     new_values={"designation": emp.designation, "employee_type": emp.employee_type,
                                                 "expected_end_date": expected_end_date.isoformat() if expected_end_date else None},
                                     created_by=actor.id))
    audit.record("create", "employee", emp.id, module="employees", actor=actor,
                 new={"employee_code": emp.employee_code, "full_name": emp.full_name, "email": emp.email,
                      "employee_type": emp.employee_type})
    return emp


def save_sensitive(emp: Employee, s: dict, actor) -> None:
    """Aadhaar / PAN / bank - only the values provided are changed (blank = keep what's stored)."""
    s = {k: (v or "").strip() for k, v in (s or {}).items()}
    if s.get("aadhaar") or s.get("pan"):
        ident = db.session.get(EmployeeIdentity, emp.id)
        if ident is None:
            ident = EmployeeIdentity(employee_id=emp.id)
            db.session.add(ident)
        if s.get("aadhaar"):
            a = s["aadhaar"].replace(" ", "")
            if not AADHAAR_RE.match(a):
                raise PeopleError("Aadhaar must be 12 digits.")
            ident.aadhaar_enc, ident.aadhaar_last4 = encrypt(a), last4(a)
        if s.get("pan"):
            ident.pan_enc, ident.pan_masked = encrypt(s["pan"].upper()), mask_pan(s["pan"].upper())
        ident.updated_by = actor.id
    if s.get("account_no"):
        acct_no = s["account_no"].replace(" ", "")
        db.session.execute(update(EmployeeBankAccount).where(EmployeeBankAccount.employee_id == emp.id,
                                                             EmployeeBankAccount.deleted_at.is_(None))
                           .values(is_primary=False, deleted_at=_now()))
        db.session.flush()
        db.session.add(EmployeeBankAccount(employee_id=emp.id, account_holder=s.get("bank_holder") or emp.full_name,
                                           bank_name=s.get("bank_name") or "", branch=s.get("bank_branch") or None,
                                           account_no_enc=encrypt(acct_no), account_last4=last4(acct_no),
                                           ifsc=(s.get("ifsc") or "").upper(), created_by=actor.id))
    elif any(s.get(k) for k in ("bank_holder", "bank_name", "bank_branch", "ifsc")):
        acct = db.session.scalar(select(EmployeeBankAccount).where(EmployeeBankAccount.employee_id == emp.id,
                                                                   EmployeeBankAccount.is_primary.is_(True),
                                                                   EmployeeBankAccount.deleted_at.is_(None)))
        if acct is not None:
            acct.account_holder = s.get("bank_holder") or acct.account_holder
            acct.bank_name = s.get("bank_name") or acct.bank_name
            acct.branch = s.get("bank_branch") or acct.branch
            acct.ifsc = (s.get("ifsc") or acct.ifsc).upper()


def _save_education(emp: Employee, f: dict) -> None:
    for i in range(3):
        if f.get(f"edu{i}_degree"):
            score = f.get(f"edu{i}_score")
            db.session.add(EmployeeEducation(employee_id=emp.id, degree=f[f"edu{i}_degree"],
                                             specialization=f.get(f"edu{i}_specialization") or None,
                                             college=f.get(f"edu{i}_college") or None,
                                             university=f.get(f"edu{i}_university") or None,
                                             passing_year=int(f[f"edu{i}_year"]) if f.get(f"edu{i}_year") else None,
                                             score=Decimal(str(score)) if score not in (None, "") else None,
                                             score_type=f.get(f"edu{i}_score_type") or None))


def _photo_from_links(emp: Employee) -> None:
    """The registration photo becomes the employee's profile picture (DP)."""
    fid = db.session.scalar(select(FileLink.file_id).where(FileLink.entity_type == "employee",
                                                          FileLink.entity_id == emp.id, FileLink.category == "photo",
                                                          FileLink.deleted_at.is_(None))
                            .order_by(FileLink.created_at.desc()).limit(1))
    if fid:
        emp.photo_file_id = fid


def set_photo(emp: Employee, file, actor) -> None:
    """Change the DP (the employee themself or an admin). Earlier photos stay in the documents list."""
    db.session.add(FileLink(file_id=file.id, entity_type="employee", entity_id=emp.id, category="photo"))
    old = emp.photo_file_id
    emp.photo_file_id = file.id
    emp.updated_by = actor.id
    audit.record("update", "employee", emp.id, module="employees", actor=actor,
                 old={"photo_file_id": old}, new={"photo_file_id": file.id}, reason="Profile photo changed")


PROFILE_FIELDS = ["full_name", "phone", "alt_phone", "date_of_birth", "gender", "blood_group", "current_address",
                  "permanent_address", "experience_years", "previous_company", "previous_role", "github_url",
                  "linkedin_url", "portfolio_url"]


def update_details(emp: Employee, f: dict, s: dict, actor) -> None:
    """Admin edits an employee's personal / work / education details (the same fields as registration)."""
    before = audit.snapshot(emp, PROFILE_FIELDS)
    for k in PROFILE_FIELDS:
        if k in f:
            v = f[k]
            setattr(emp, k, (v.strip() or None) if isinstance(v, str) else v)
    emp.name_as_aadhaar = emp.full_name
    save_sensitive(emp, s, actor)
    ec = db.session.scalar(select(EmployeeEmergencyContact).where(EmployeeEmergencyContact.employee_id == emp.id).limit(1))
    if f.get("emergency_name") and f.get("emergency_phone"):
        if ec is None:
            ec = EmployeeEmergencyContact(employee_id=emp.id, name="", phone="")
            db.session.add(ec)
        ec.name, ec.phone = f["emergency_name"], f["emergency_phone"]
        ec.relationship, ec.address = f.get("emergency_relationship") or None, f.get("emergency_address") or None
    if f.get("edu0_degree"):
        for row in db.session.scalars(select(EmployeeEducation).where(EmployeeEducation.employee_id == emp.id)):
            db.session.delete(row)
        db.session.flush()
        _save_education(emp, f)
    db.session.execute(EmployeeSkill.__table__.delete().where(EmployeeSkill.employee_id == emp.id))
    _sync_skills(emp, f.get("technical_skills", ""), "technical")
    _sync_skills(emp, f.get("soft_skills", ""), "soft")
    if emp.user_id:
        user = db.session.get(User, emp.user_id)
        user.full_name, user.phone = emp.full_name, emp.phone
    emp.updated_by = actor.id
    old, new = audit.changes(before, audit.snapshot(emp, PROFILE_FIELDS))
    audit.record("update", "employee", emp.id, module="employees", actor=actor, old=old or None, new=new or None,
                 reason="Details edited by admin")


def employee_form_data(emp: Employee) -> dict:
    """Current values in the registration-form shape (for the admin edit form)."""
    out = {k: getattr(emp, k) for k in PROFILE_FIELDS + ["email"]}
    out["same_address"] = bool(emp.current_address and emp.current_address == emp.permanent_address)
    ec = db.session.scalar(select(EmployeeEmergencyContact).where(EmployeeEmergencyContact.employee_id == emp.id).limit(1))
    if ec:
        out.update(emergency_name=ec.name, emergency_relationship=ec.relationship, emergency_phone=ec.phone,
                   emergency_address=ec.address)
    edus = db.session.scalars(select(EmployeeEducation).where(EmployeeEducation.employee_id == emp.id)
                              .order_by(EmployeeEducation.passing_year.desc().nulls_last())).all()
    for i, ed in enumerate(edus[:3]):
        out.update({f"edu{i}_degree": ed.degree, f"edu{i}_specialization": ed.specialization,
                    f"edu{i}_college": ed.college, f"edu{i}_university": ed.university,
                    f"edu{i}_year": ed.passing_year, f"edu{i}_score": ed.score, f"edu{i}_score_type": ed.score_type})
    rows = db.session.execute(select(Skill.name, EmployeeSkill.kind).join(EmployeeSkill, EmployeeSkill.skill_id == Skill.id)
                              .where(EmployeeSkill.employee_id == emp.id)).all()
    out["technical_skills"] = ", ".join(n for n, k in rows if k == "technical")
    out["soft_skills"] = ", ".join(n for n, k in rows if k == "soft")
    acct = db.session.scalar(select(EmployeeBankAccount).where(EmployeeBankAccount.employee_id == emp.id,
                                                               EmployeeBankAccount.is_primary.is_(True),
                                                               EmployeeBankAccount.deleted_at.is_(None)))
    if acct:
        out.update(bank_holder=acct.account_holder, bank_name=acct.bank_name, bank_branch=acct.branch, ifsc=acct.ifsc)
    return out


def _sync_skills(emp: Employee, text: str, kind: str) -> None:
    for name in {n.strip() for n in (text or "").split(",") if n.strip()}:
        sk = db.session.scalar(select(Skill).where(func.lower(Skill.name) == name.lower()))
        if sk is None:
            sk = Skill(name=name[:60])
            db.session.add(sk)
            db.session.flush()
        if not db.session.get(EmployeeSkill, (emp.id, sk.id)):
            db.session.add(EmployeeSkill(employee_id=emp.id, skill_id=sk.id, kind=kind))


def reject(app_id: uuid.UUID, reason: str, actor) -> EmployeeApplication:
    if not reason.strip():
        raise PeopleError("A reason is required.")
    won = db.session.execute(update(EmployeeApplication)
                             .where(EmployeeApplication.id == app_id, EmployeeApplication.status == "pending_approval")
                             .values(status="rejected", reviewed_by=actor.id, reviewed_at=_now(),
                                     rejection_reason=reason.strip())
                             .returning(EmployeeApplication.id)).first()
    if won is None:
        raise PeopleError("This application was already reviewed.")
    app_ = db.session.get(EmployeeApplication, app_id)
    db.session.refresh(app_)
    audit.record("reject", "employee_application", app_id, module="employees", actor=actor, reason=reason.strip())
    send_email(app_.email, "Your Fynity application", "application_rejected",
               name=(app_.form_data or {}).get("full_name") or "there")
    return app_


def grant_login(emp: Employee, actor) -> User:
    """Create the employee's portal login (role employee) and email a password set-up link."""
    from app.services.accounts import issue_password_link
    if emp.user_id:
        return db.session.get(User, emp.user_id)
    existing = db.session.scalar(select(User).where(func.lower(User.email) == emp.email.lower()))
    if existing is not None:
        raise PeopleError("A login already exists with this email.")
    user = User(email=emp.email, full_name=emp.full_name, role="employee", status="pending_setup",
                phone=emp.phone, created_by=actor.id)
    db.session.add(user)
    db.session.flush()
    emp.user_id = user.id
    issue_password_link(user, "password_setup", actor=actor)
    return user


# ------------------------------------------------------------------ manual add / employment changes

def create_manual(data: dict, actor, sensitive: dict | None = None) -> Employee:
    """Admin adds an employee / trainer themselves (no registration link needed)."""
    f = {k: (v.isoformat() if isinstance(v, date) else (str(v) if isinstance(v, Decimal) else v)) for k, v in data.items()}
    emp = build_employee(f, sensitive or {}, actor, employee_type=data["employee_type"],
                         designation=data.get("designation"), department=data.get("department"),
                         employment_type=data.get("employment_type"), joining_date=data.get("joining_date"),
                         expected_end_date=data.get("expected_end_date"), work_location=data.get("work_location"))
    if data.get("create_login"):
        grant_login(emp, actor)
    return emp


CHANGE_FIELDS = {"designation": "designation", "department": "department", "employment_type": "employment_type",
                 "work_location": "designation", "reporting_manager_id": "manager", "status": "status"}


def change_employment(emp: Employee, data: dict, effective: date, reason: str, actor) -> None:
    fields = ["employee_type", "designation", "department", "employment_type", "work_location", "joining_date",
              "expected_end_date", "reporting_manager_id", "status", "exit_date", "exit_reason"]
    before = audit.snapshot(emp, fields)
    for k in fields:
        if k in data:
            v = data[k]
            setattr(emp, k, (v.strip() or None) if isinstance(v, str) else v)
    if emp.status in ("resigned", "terminated", "inactive") and emp.user_id:
        from app.security.sessions import revoke_all
        user = db.session.get(User, emp.user_id)
        if user.status != "deactivated":
            user.status = "deactivated"
            revoke_all(user.id)
    elif emp.status == "active" and emp.user_id:
        user = db.session.get(User, emp.user_id)
        if user.status == "deactivated":
            user.status = "active" if user.password_hash else "pending_setup"
    if emp.joining_date and emp.expected_end_date and emp.expected_end_date < emp.joining_date:
        raise PeopleError("The expected end date is before the joining date.")
    emp.updated_by = actor.id
    old, new = audit.changes(before, audit.snapshot(emp, fields))
    if not new:
        return
    ctype = "exit" if emp.status in ("resigned", "terminated") and "status" in new else (
        "status" if "status" in new else ("designation" if "designation" in new else
                                          ("department" if "department" in new else
                                           ("manager" if "reporting_manager_id" in new else "employment_type"))))
    db.session.add(EmploymentHistory(employee_id=emp.id, change_type=ctype, effective_date=effective,
                                     old_values=old, new_values=new, reason=reason or None, created_by=actor.id))
    audit.record("employment_change", "employee", emp.id, module="employees", actor=actor, old=old, new=new,
                 reason=reason or None)


def reveal(emp: Employee, what: str, actor) -> str | None:
    """Full Aadhaar / PAN / bank account — logged every time (PRD §24.2)."""
    value = None
    if what in ("aadhaar", "pan"):
        ident = db.session.get(EmployeeIdentity, emp.id)
        value = decrypt(getattr(ident, f"{what}_enc")) if ident else None
    elif what == "bank":
        acct = db.session.scalar(select(EmployeeBankAccount).where(EmployeeBankAccount.employee_id == emp.id,
                                                                   EmployeeBankAccount.is_primary.is_(True),
                                                                   EmployeeBankAccount.deleted_at.is_(None)))
        value = decrypt(acct.account_no_enc) if acct else None
    audit.record("view_sensitive", "employee", emp.id, module="employees", actor=actor, refs={"field": what})
    return value


def employee_for_user(user) -> Employee | None:
    if not user or not user.is_authenticated:
        return None
    return db.session.scalar(select(Employee).where(Employee.user_id == user.id))


def set_archived(emp: Employee, archived: bool, actor) -> None:
    """Archive hides the employee from everyday lists; nothing is deleted. Restoring brings them back."""
    emp.archived_at = _now() if archived else None
    emp.updated_by = actor.id
    audit.record("archive" if archived else "restore", "employee", emp.id, module="employees", actor=actor)


def photo_file_id_for_user(user) -> uuid.UUID | None:
    if not user or not user.is_authenticated:
        return None
    pid = db.session.scalar(select(Employee.photo_file_id).where(Employee.user_id == user.id))
    return pid or user.avatar_file_id


# ------------------------------------------------------------------ quick trainer record (no login)

NO_EMAIL_DOMAIN = "no-email.fynity.invalid"


def quick_trainer(data: dict, actor) -> Employee:
    """A minimal trainer record for tracking — e.g. a guest trainer for a workshop that is already over.

    Name is enough; email / phone optional (a placeholder email is stored when none is given). Optionally adds them
    to a workshop / program with their agreed fee and records what was already paid as a trainer-payment expense."""
    from decimal import Decimal
    from app.models import Engagement, EngagementMember, FinanceCategory, WorkshopSection
    name = (data.get("full_name") or "").strip()
    if not name:
        raise PeopleError("Enter the trainer's name.")
    email = (data.get("email") or "").strip().lower()
    if email and db.session.scalar(select(Employee.id).where(Employee.email == email)):
        raise PeopleError("Someone with this email is already in the portal — open their profile instead.")
    start, end = data.get("start_date"), data.get("end_date")
    if start and end and end < start:
        raise PeopleError("The end date is before the start date.")
    fee = Decimal(str(data["agreed_fee"])) if data.get("agreed_fee") not in (None, "") else None
    paid = Decimal(str(data["amount_paid"])) if data.get("amount_paid") not in (None, "") else Decimal("0")
    if paid < 0 or (fee is not None and fee < 0):
        raise PeopleError("Amounts can't be negative.")
    eng = db.session.get(Engagement, data["engagement_id"]) if data.get("engagement_id") else None
    section = db.session.get(WorkshopSection, data["section_id"]) if data.get("section_id") else None
    if section is not None and (eng is None or section.engagement_id != eng.id):
        raise PeopleError("That section / centre doesn't belong to the chosen workshop or program.")
    if paid and not data.get("bank_account_id"):
        raise PeopleError("Choose the account the payment was made from.")

    code = new_employee_code()
    emp = Employee(employee_code=code, full_name=name[:120], email=email or f"{code.lower()}@{NO_EMAIL_DOMAIN}",
                   phone=(data.get("phone") or "").strip() or None, employee_type=data.get("employee_type") or "trainer",
                   designation=(data.get("designation") or "Trainer").strip()[:120], employment_type="freelance",
                   joining_date=start, expected_end_date=end,
                   status="inactive" if data.get("past") else "active",
                   exit_date=end if data.get("past") else None, created_by=actor.id, updated_by=actor.id)
    db.session.add(emp)
    db.session.flush()
    if eng is not None:
        db.session.add(EngagementMember(engagement_id=eng.id, employee_id=emp.id, section_id=section.id if section else None,
                                        role="trainer", agreed_fee=fee, assigned_from=start, assigned_to=end,
                                        responsibilities=(data.get("notes") or "").strip() or None, created_by=actor.id))
    if paid:
        from app.services import expenses
        cat = db.session.scalar(select(FinanceCategory.id).where(FinanceCategory.code == "trainer_payment"))
        expenses.record_expense(expense_date=data.get("paid_on") or end or start or today_ist(), category_id=cat,
                                description=f"Trainer fee – {name}" + (f" ({eng.code})" if eng else ""), amount=paid,
                                paid_source="company_account", bank_account_id=data["bank_account_id"],
                                engagement_id=eng.id if eng else None, section_id=section.id if section else None,
                                payee_employee_id=emp.id, payment_method=data.get("payment_method") or None,
                                reference_no=data.get("reference_no"), actor=actor)
    audit.record("create", "employee", emp.id, module="employees", actor=actor,
                 new={"employee_code": code, "full_name": name, "quick": True, "engagement": eng.code if eng else None,
                      "agreed_fee": fee, "paid": paid})
    return emp
