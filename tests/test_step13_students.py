"""Student registration forms, FYN-<yy>-2801 IDs, admin approval and public certificate verification."""
from __future__ import annotations

import io
import re
from datetime import date

from sqlalchemy import select

from app.extensions import db
from tests.test_step3_settings_clients import PNG
from tests.test_step9_changes import admin  # noqa: F401  (fixture)


def _field_rows(fields):
    data = {}
    for i, f in enumerate(fields):
        data.update({f"f-{i}-key": f["key"], f"f-{i}-delete": "0", f"f-{i}-label": f["label"], f"f-{i}-type": f["type"],
                     f"f-{i}-options": "\n".join(f["options"])})
        if f["required"]:
            data[f"f-{i}-required"] = "y"
    return data


def _make_form(app, admin, title="Python workshop – NEC college", **extra):
    from app.models import RegForm
    from app.services.students import default_fields
    with app.app_context():
        fields = default_fields()
    data = {"title": title, "purpose": "workshop", "college_name": "Narasaraopeta Engineering College", "intro": "",
            "event_name": "Python, NumPy & Pandas with EDA", "event_start": "2026-10-22", "event_end": "2026-10-25",
            "department": "Department of AIML", "cert_type": "participation", "closes_on": "", "engagement_id": "",
            "logo": (io.BytesIO(PNG), "nec.png"), **_field_rows(fields), **extra}
    res = admin.post("/students/forms/new", data=data, content_type="multipart/form-data")
    assert res.status_code == 302, re.findall(rb'flash-error">([^<]+)', res.data)
    with app.app_context():
        f = db.session.scalars(select(RegForm).where(RegForm.title == title)).one()
        return f.id, f.token


def _answers(name="Guduri Pooja Sri", email="pooja@example.com"):
    return {"x-email": email, "x-full_name": name, "x-phone": "9876543210", "x-whatsapp": "9876543210",
            "x-dob": "2004-05-06", "x-gender": "Female", "x-blood_group": "O+", "x-address": "1-2-3, Main road",
            "x-city": "Narasaraopet", "x-district": "Palnadu", "x-state": "Andhra Pradesh", "x-pincode": "522601",
            "x-emergency_name": "Ramesh", "x-emergency_relation": "Father", "x-emergency_phone": "9123456780",
            "x-disability": "No", "x-qualification": "B.Tech", "x-qualification_college": "NEC",
            "x-specialization": "AIML", "x-qualification_year": "2026", "x-qualification_result": "8.4",
            "x-inter_college": "Sri Chaitanya", "x-inter_year": "2022", "x-inter_result": "92",
            "x-ssc_year": "2020", "x-ssc_result": "9.5", "x-languages": "Python, C"}


def test_registration_ids_approval_and_verification(app, admin):
    from app.models import Certificate, RegSubmission
    form_id, token = _make_form(app, admin)
    anon = app.test_client()
    page = anon.get(f"/r/{token}").data.decode()
    assert "Python workshop – NEC college" in page and "Full Name (as per Aadhaar)" in page and "/verify/logo/" in page
    csrf = re.search(r'name="csrf_token" type="hidden" value="([^"]+)"', page)
    base = {"csrf_token": csrf.group(1)} if csrf else {}

    bad = anon.post(f"/r/{token}", data={**base, **_answers(), "x-phone": "12345"}).data.decode()
    assert "valid 10-digit" in bad
    done = anon.post(f"/r/{token}", data={**base, **_answers()}).data.decode()
    yy = date.today().strftime("%y")
    assert "Thank you, Guduri" in done and "FYN-" not in done              # no code on the thank-you page
    done2 = anon.post(f"/r/{token}", data={**base, **_answers("Ravi Kumar", "ravi@example.com")}).data.decode()
    assert "FYN-" not in done2
    with app.app_context():
        assert sorted(s.reg_no for s in db.session.scalars(select(RegSubmission).where(RegSubmission.form_id == form_id)))             == [f"FYN-{yy}-2801", f"FYN-{yy}-2802"]

    # not approved yet → not verifiable
    assert b"CERTIFICATE NOT FOUND" in anon.get(f"/verify/FYN-{yy}-2801").data
    with app.app_context():
        ids = [str(s.id) for s in db.session.scalars(select(RegSubmission).where(RegSubmission.form_id == form_id))]
    assert admin.post(f"/students/forms/{form_id}/approve", data={"ids": ids}).status_code == 302
    page = anon.get(f"/verify?id=fyn-{yy}-2801", follow_redirects=True).data.decode()
    assert "CERTIFICATE VALIDATED" in page and "GUDURI POOJA SRI" in page and "Department of AIML" in page
    assert "22 Oct 2026" in page and "aicte-logo" in page and "/verify/logo/" in page and "VALID" in page
    assert anon.get(f"/verify/logo/{form_id}").status_code == 200

    with app.app_context():
        cert = db.session.scalars(select(Certificate).where(Certificate.cert_no == f"FYN-{yy}-2802")).one()
        cid = cert.id
    admin.post(f"/students/certificates/{cid}", data={"action": "revoke", "reason": "Did not attend"})
    assert b"CERTIFICATE REVOKED" in anon.get(f"/verify/FYN-{yy}-2802").data
    assert b"NOT FOUND" in anon.get("/verify/FYN-99-0001").data
    assert "GUDURI POOJA SRI".title() in admin.get("/students/certificates").data.decode().title()


def test_serial_restarts_every_year(app):
    from app.services.students import allocate_reg_no
    with app.app_context():
        assert allocate_reg_no(date(2031, 3, 1)) == "FYN-31-2801"
        assert allocate_reg_no(date(2031, 7, 1)) == "FYN-31-2802"
        assert allocate_reg_no(date(2032, 1, 2)) == "FYN-32-2801"
        db.session.rollback()


def test_custom_fields_and_closed_form(app, admin):
    from app.models import RegForm
    fields = [{"key": "full_name", "label": "Full Name", "type": "text", "required": True, "options": []},
              {"key": "", "label": "T-shirt size", "type": "select", "required": True, "options": ["S", "M", "L"]}]
    form_id, token = _make_form(app, admin, title="Bootcamp Dec", **{k: v for k, v in {}.items()})
    # replace the fields with a small custom set
    data = {"title": "Bootcamp Dec", "purpose": "bootcamp", "college_name": "", "intro": "", "event_name": "Bootcamp",
            "event_start": "", "event_end": "", "department": "", "cert_type": "completion", "closes_on": "",
            "engagement_id": "", **_field_rows(fields)}
    assert admin.post(f"/students/forms/{form_id}/edit", data=data).status_code == 302
    with app.app_context():
        f = db.session.get(RegForm, form_id)
        assert [x["label"] for x in f.fields] == ["Full Name", "T-shirt size"] and f.fields[1]["key"] == "t_shirt_size"
    page = app.test_client().get(f"/r/{token}").data.decode()
    assert "T-shirt size" in page and "Blood Group" not in page
    admin.post(f"/students/forms/{form_id}/status")
    assert b"closed" in app.test_client().get(f"/r/{token}").data


def test_student_gets_confirmation_email_and_field_rules(app, admin, outbox):
    form_id, token = _make_form(app, admin, title="Bootcamp Jan")
    anon = app.test_client()
    app.config["ALLOWED_EMAIL_DOMAINS"] = "gmail.com"
    try:
        bad = anon.post(f"/r/{token}", data={**_answers("R4vi 123", "ravi@yahoo.com"), "x-phone": "1234567890"}).data.decode()
        assert "Use a @gmail.com address" in bad and "letters only" in bad and "valid 10-digit Indian mobile" in bad
        outbox.clear()
        ok = anon.post(f"/r/{token}", data={**_answers("Sita Devi", "sita.devi@gmail.com"), "x-phone": "+91 98765 43210"}).data.decode()
        assert "Thank you, Sita" in ok and "sita.devi@gmail.com" in ok
    finally:
        app.config["ALLOWED_EMAIL_DOMAINS"] = ""
    mail = outbox[-1]
    assert mail["to"] == "sita.devi@gmail.com" and mail["subject"].startswith("Registration received")
    assert "Your registration details" in mail["html"] and "+91 9876543210" in mail["html"]
    assert "cid:fynity-logo" in mail["html"] and "FYN-" not in mail["html"]
