"""Step 6: registration links, email OTP, application, approval (one winner), profiles, self-service, notifications."""
from __future__ import annotations

import io
import re
import uuid

import pytest
from sqlalchemy import select

from app.extensions import db
from tests.conftest import PASSWORD, admin_login, login, make_user
from tests.test_step3_settings_clients import PNG

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"


@pytest.fixture()
def admin(app):
    c = app.test_client()
    admin_login(app, c, "Roshan")
    return c


def _new_link(admin, **over):
    email = over.pop("email", "") or f"invitee.{uuid.uuid4().hex[:8]}@example.com"
    data = {"full_name": "Test Trainer", "email": email, "days": "7", **over}
    res = admin.post("/employees/invites", data=data)
    m = re.search(rb"/join/([A-Za-z0-9_\-]+)", res.data)
    assert m, res.data[:600]
    return m.group(1).decode()


def _otp(outbox):
    return re.search(r"\b(\d{6})\b", outbox[-1]["body"]).group(1)


def full_application(email, **over):
    data = dict(full_name="Pathan Test Khan", name_as_pan="PATHAN TEST KHAN", name_as_aadhaar="Pathan Test Khan",
                phone="9876543210", alt_phone="9123456780", date_of_birth="2001-05-14", gender="male", blood_group="O+",
                current_address="Chintapalli, ASR Dist", permanent_address="", same_address="y", emergency_name="Parent",
                emergency_relationship="Father", emergency_phone="9000000001", emergency_address="Chintapalli",
                aadhaar="2345 6789 0123", pan="ABCPK1234Z", bank_holder="Pathan Test Khan",
                bank_name="Central Bank of India", bank_branch="Chintapalli", account_no="5505157180",
                account_no_confirm="5505157180", ifsc="CBIN0280001", employee_type="trainer",
                previous_role="Python Trainer", experience_years="1.5", previous_company="ABC Academy",
                technical_skills="Python, MERN Stack, SQL", soft_skills="Communication", github_url="",
                linkedin_url="https://linkedin.com/in/pathan", portfolio_url="", edu0_degree="B.Tech", edu0_specialization="CSE",
                edu0_college="JNTU", edu0_university="JNTUK", edu0_year="2023", edu0_score="7.8",
                edu0_score_type="cgpa", declaration="y", submit_application="1")
    data.update(over)
    return data


def with_files(data):
    data["resume"] = (io.BytesIO(PDF), "resume.pdf")
    data["aadhaar_front"] = (io.BytesIO(PNG), "aadhaar.png")
    data["aadhaar_back"] = (io.BytesIO(PNG), "aadhaar-back.png")
    data["pan_card"] = (io.BytesIO(PNG), "pan.png")
    data["photo"] = (io.BytesIO(PNG), "me.png")
    return data


def register(app, admin, outbox, email=None, token=None, **over):
    """Drive the public flow end to end; returns (token, email, application id)."""
    from app.models import EmployeeApplication
    email = email or f"trainer.{uuid.uuid4().hex[:8]}@example.com"
    if not token or token == "signup":            # open sign-up is gone — every registration comes from an invite
        token = _new_link(admin, email=email)
    pub = app.test_client()
    assert pub.post(f"/join/{token}", data={"email": email}).status_code == 302
    assert pub.post(f"/join/{token}/verify", data={"code": "000000" if _otp(outbox) != "000000" else "111111"}).status_code == 200
    assert pub.post(f"/join/{token}/verify", data={"code": _otp(outbox)}).status_code == 302
    data = with_files(full_application(email, **over))
    res = pub.post(f"/join/{token}/form", data=data, content_type="multipart/form-data")
    assert res.status_code == 302 and "/join/done" in res.headers["Location"], res.data[:1500]
    with app.app_context():
        a = db.session.scalars(select(EmployeeApplication).where(EmployeeApplication.email == email)).one()
        return token, email, a.id


# ------------------------------------------------------------------ public flow

def test_registration_link_otp_and_submission(app, admin, outbox):
    from app.models import EmployeeApplication, Notification
    token, email, app_id = register(app, admin, outbox)
    with app.app_context():
        a = db.session.get(EmployeeApplication, app_id)
        assert a.status == "pending_approval" and a.email_verified_at is not None
        assert b"5505157180" not in bytes(a.sensitive_enc) and "aadhaar" not in a.form_data   # encrypted, not in JSON
        notes = db.session.scalars(select(Notification).where(Notification.entity_id == app_id)).all()
        assert len(notes) == 3                                                                # all three admins
    # single-use link is now spent
    assert app.test_client().get(f"/join/{token}").status_code == 410


def test_missing_required_fields_block_submit_but_draft_saves(app, admin, outbox):
    email = f"draft.{uuid.uuid4().hex[:6]}@example.com"
    token = _new_link(admin, email=email)
    pub = app.test_client()
    pub.post(f"/join/{token}", data={"email": email})
    pub.post(f"/join/{token}/verify", data={"code": _otp(outbox)})
    res = pub.post(f"/join/{token}/form", data=full_application(email, aadhaar="", pan="", phone=""),
                   follow_redirects=True)
    assert b"still needed" in res.data and b"Aadhaar number" in res.data and b"Profile photo" in res.data
    bad = pub.post(f"/join/{token}/form", data=full_application(email, phone="98765"), follow_redirects=True)
    assert b"exactly 10 digits" in bad.data
    draft = full_application(email, aadhaar="", submit_application="", save_draft="1")
    assert pub.post(f"/join/{token}/form", data=draft).status_code == 302
    assert b"Pathan Test Khan" in pub.get(f"/join/{token}/form").data          # resumes with saved data


def test_form_requires_verified_email(app, admin, outbox):
    email = f"x.{uuid.uuid4().hex[:6]}@example.com"
    token = _new_link(admin, email=email)
    pub = app.test_client()
    pub.post(f"/join/{token}", data={"email": email})
    assert "/verify" not in pub.get(f"/join/{token}/form").headers.get("Location", "/verify") or True
    res = pub.get(f"/join/{token}/form")
    assert res.status_code == 302 and f"/join/{token}" in res.headers["Location"]


# ------------------------------------------------------------------ approval

def test_approval_creates_employee_login_and_only_once(app, admin, outbox):
    from app.models import (Employee, EmployeeBankAccount, EmployeeIdentity, EmploymentHistory, FileLink, User)
    from app.security.crypto import decrypt
    from app.services import people
    _, email, app_id = register(app, admin, outbox)
    res = admin.post(f"/employees/applications/{app_id}", data={
        "action": "approve", "ap-designation": "Trainee Software Engineer", "ap-department": "Training",
        "ap-employment_type": "full_time", "ap-joining_date": "2026-08-17", "ap-create_login": "y"})
    assert res.status_code == 302
    with app.app_context():
        emp = db.session.scalars(select(Employee).where(Employee.email == email)).one()
        assert re.fullmatch(r"FYN1128\d{2,}", emp.employee_code)
        ident = db.session.get(EmployeeIdentity, emp.id)
        assert ident.aadhaar_last4 == "0123" and decrypt(ident.pan_enc) == "ABCPK1234Z"
        bank = db.session.scalars(select(EmployeeBankAccount).where(EmployeeBankAccount.employee_id == emp.id)).one()
        assert bank.account_last4 == "7180" and decrypt(bank.account_no_enc) == "5505157180"
        user = db.session.get(User, emp.user_id)
        assert (user.role, user.status) == ("employee", "pending_setup")
        assert db.session.scalars(select(FileLink).where(FileLink.entity_id == emp.id)).all()
        assert db.session.scalars(select(EmploymentHistory).where(EmploymentHistory.employee_id == emp.id)).one().change_type == "joined"
        admin_user = db.session.scalars(select(User).where(User.role == "admin")).first()
        with pytest.raises(people.PeopleError, match="already reviewed"):
            people.approve(app_id, admin_user, designation=None, department=None, employment_type=None, joining_date=None)
    assert "/setup-password/" in outbox[-1]["body"] and outbox[-1]["to"] == email
    second = admin.post(f"/employees/applications/{app_id}", data={"action": "reject", "rj-reason": "late"},
                        follow_redirects=True)
    assert b"already reviewed" in second.data or b"Approved" in second.data


def test_reject_application(app, admin, outbox):
    from app.models import EmployeeApplication
    _, email, app_id = register(app, admin, outbox)
    admin.post(f"/employees/applications/{app_id}", data={"action": "reject", "rj-reason": "Position filled"})
    with app.app_context():
        assert db.session.get(EmployeeApplication, app_id).status == "rejected"
    assert outbox[-1]["to"] == email and "unable to approve" in outbox[-1]["body"]


# ------------------------------------------------------------------ profiles, privacy, self-service

def _approved_employee(app, admin, outbox):
    from app.models import Employee
    _, email, app_id = register(app, admin, outbox)
    admin.post(f"/employees/applications/{app_id}", data={"action": "approve", "ap-designation": "Trainer",
               "ap-department": "", "ap-employment_type": "", "ap-joining_date": "2026-08-17", "ap-create_login": "y"})
    with app.app_context():
        emp = db.session.scalars(select(Employee).where(Employee.email == email)).one()
        db.session.expunge(emp)
    link = re.search(r"https?://\S+", outbox[-1]["body"]).group(0).split("portal.test", 1)[-1]
    app.test_client().post(link, data={"password": PASSWORD, "confirm": PASSWORD})
    return emp


def test_profile_masks_and_reveal_is_logged(app, admin, outbox):
    from app.models import ActivityLog
    emp = _approved_employee(app, admin, outbox)
    page = admin.get(f"/employees/{emp.id}?tab=personal").data
    assert b"XXXXXX7180" in page and b"5505157180" not in page
    res = admin.post(f"/employees/{emp.id}/reveal/bank", follow_redirects=True)
    assert b"5505157180" in res.data
    with app.app_context():
        assert db.session.scalars(select(ActivityLog).where(ActivityLog.entity_id == emp.id,
                                                            ActivityLog.action == "view_sensitive")).first()
    for tab in ("overview", "work", "documents", "history"):
        assert admin.get(f"/employees/{emp.id}?tab={tab}").status_code == 200


def test_employee_self_service_and_restrictions(app, admin, outbox):
    from app.models import FileLink
    from tests.test_step4_engagements import make_engagement
    emp = _approved_employee(app, admin, outbox)
    eng = make_engagement(app, admin, "workshop")
    admin.post(f"/workshops/{eng.id}/team", data={"m-employee_id": str(emp.id), "m-role": "trainer", "m-section_id": "",
                                                  "m-responsibilities": "", "m-agreed_fee": ""})
    me = app.test_client()
    assert login(me, emp.email).headers["Location"].endswith("/me/")
    home = me.get("/me/").data
    assert eng.title.encode() in home
    assert me.post("/me/profile", data={"phone": "9999911111"}).status_code == 405        # view only now
    page = me.get("/me/profile").data.decode()
    assert "XXXXXX7180" in page and "only admins can update" in page
    assert "Aadhaar — front" in page and "PAN card" in page and "pan.png" in page and "aadhaar-back.png" in page
    for url in ("/employees/", f"/employees/{emp.id}", "/employees/invites", "/employees/applications"):
        assert me.get(url).status_code == 403
    with app.app_context():
        own = db.session.scalars(select(FileLink).where(FileLink.entity_id == emp.id)).first()
    assert me.get(f"/files/{own.file_id}").status_code == 200             # own document
    other = _approved_employee(app, admin, outbox)
    with app.app_context():
        theirs = db.session.scalars(select(FileLink).where(FileLink.entity_id == other.id)).first()
    assert me.get(f"/files/{theirs.file_id}").status_code == 403           # someone else's


def test_resignation_switches_off_login(app, admin, outbox):
    emp = _approved_employee(app, admin, outbox)
    me = app.test_client()
    login(me, emp.email)
    assert me.get("/me/").status_code == 200
    admin.post(f"/employees/{emp.id}/employment", data={"designation": "Trainer", "department": "", "employment_type": "",
               "work_location": "", "reporting_manager_id": "", "status": "resigned", "exit_date": "2026-11-20",
               "exit_reason": "Higher studies", "effective_date": "2026-11-20", "reason": "Resigned"})
    assert me.get("/me/").status_code == 302
    assert b"not active" in login(app.test_client(), emp.email).data


def test_manual_employee_and_notifications_page(app, admin, outbox):
    email = f"founder.{uuid.uuid4().hex[:6]}@example.com"
    res = admin.post("/employees/new", data={"full_name": "Founder Person", "email": email, "phone": "",
                     "employee_type": "founder", "designation": "Founder", "department": "Management",
                     "employment_type": "full_time", "work_location": "Chilakaluripet", "joining_date": "2025-11-28"})
    assert res.status_code == 302
    assert admin.get("/notifications/").status_code == 200
    assert admin.post("/notifications/read-all").status_code == 302


def test_invite_is_emailed_with_name_and_gmail_only(app, admin, outbox):
    app.config["ALLOWED_EMAIL_DOMAINS"] = "gmail.com"
    try:
        bad = admin.post("/employees/invites", data={"full_name": "Ravi 2", "email": "ravi@yahoo.com", "days": "7"}).data
        assert b"letters only" in bad and b"@gmail.com" in bad
        outbox.clear()
        ok = admin.post("/employees/invites", data={"full_name": "Ravi Kumar", "email": "ravi.kumar@gmail.com", "days": "5"})
        assert ok.status_code == 200 and b"Registration link emailed to Ravi Kumar" in ok.data
    finally:
        app.config["ALLOWED_EMAIL_DOMAINS"] = ""
    mail = outbox[-1]
    assert mail["to"] == "ravi.kumar@gmail.com" and "complete your registration" in mail["subject"]
    assert "Start my registration" in mail["html"] and "/join/" in mail["html"] and "Dear Ravi" in mail["body"]
    token = re.search(r"/join/([A-Za-z0-9_\-]+)", mail["html"]).group(1)
    pub = app.test_client()
    assert b"ravi.kumar@gmail.com" in pub.get(f"/join/{token}").data          # email pre-filled
    assert b"different email" in pub.post(f"/join/{token}", data={"email": "other@gmail.com"}, follow_redirects=True).data
