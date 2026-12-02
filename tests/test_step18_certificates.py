"""Certificate design upload, placement, PDF rendering, batch email sending, CSV import, corrections, download."""
from __future__ import annotations

import io
import re

from sqlalchemy import select

from app.extensions import db
from tests.test_step13_students import _make_form
from tests.test_step9_changes import admin  # noqa: F401  (fixture)


def _design_pdf() -> bytes:
    """An A4-landscape 'certificate' with some wording, like one exported from Canva."""
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=landscape(A4))
    c.setFont("Helvetica-Bold", 30)
    c.drawCentredString(421, 480, "CERTIFICATE OF PARTICIPATION")
    c.setFont("Helvetica", 14)
    c.drawCentredString(421, 330, "has successfully participated in the workshop")
    c.save()
    return buf.getvalue()


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    return " ".join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages)


CSV = ("Timestamp,Email Address,Full Name (as per certificate),Phone Number,College Name,Branch\n"
       "2026/11/20 10:00:00,anita@example.com,Anita Sharma,9876543210,NEC,CSE\n"
       "2026/11/20 10:05:00,BAD-EMAIL,Vikram Rao,9876500000,NEC,ECE\n"
       "2026/11/20 10:06:00,kiran@example.com,Kiran  Kumar,,NEC,AIML\n"
       "2026/11/20 10:07:00,anita@example.com,Anita Sharma,9876543210,NEC,CSE\n"
       ",,,,,\n")


def test_import_design_place_send_and_download(app, admin, outbox):
    from app.models import Certificate, EmailLog, RegSubmission
    form_id, _ = _make_form(app, admin, title="AI workshop – cert batch")

    # 1. import a Google Form CSV: columns are guessed, duplicates / blank rows skipped, bad emails flagged
    page = admin.post(f"/students/forms/{form_id}/import", data={"csv": (io.BytesIO(CSV.encode()), "responses.csv")},
                      content_type="multipart/form-data").data.decode()
    assert "4 responses found" in page or "5 responses found" in page
    name_col = re.search(r'id="name_col"[^>]*>.*?<option value="(\d+)" selected', page, re.S).group(1)
    email_col = re.search(r'id="email_col"[^>]*>.*?<option value="(\d+)" selected', page, re.S).group(1)
    assert (name_col, email_col) == ("2", "1")
    csv_text = re.search(r'<textarea name="csv_text" hidden>(.*?)</textarea>', page, re.S).group(1)
    import html
    res = admin.post(f"/students/forms/{form_id}/import", data={
        "csv_text": html.unescape(csv_text), "name_col": "2", "email_col": "1", "phone_col": "3", "approve": "on"})
    assert res.status_code == 302
    with app.app_context():
        subs = db.session.scalars(select(RegSubmission).where(RegSubmission.form_id == form_id)
                                  .order_by(RegSubmission.reg_no)).all()
        assert [s.full_name for s in subs] == ["Anita Sharma", "Vikram Rao", "Kiran Kumar"]
        assert subs[1].email is None and subs[0].data["branch"] == "CSE"
        assert all(s.status == "approved" for s in subs)

    # 2. correct a typo: the certificate follows
    kiran = subs[2]
    assert admin.post(f"/students/registrations/{kiran.id}/edit", data={
        "full_name": "Kiran Kumar Reddy", "email": "kiran@example.com", "phone": "9000000001"}).status_code == 302
    with app.app_context():
        assert db.session.scalars(select(Certificate).where(Certificate.submission_id == kiran.id)).one() \
            .student_name == "Kiran Kumar Reddy"

    # 3. upload the design and place the name
    assert b"Upload your certificate design" in admin.get(f"/students/forms/{form_id}/certificate").data
    res = admin.post(f"/students/forms/{form_id}/certificate", data={
        "action": "upload", "design": (io.BytesIO(_design_pdf()), "design.pdf")}, content_type="multipart/form-data")
    assert res.status_code == 302
    page = admin.get(f"/students/forms/{form_id}/certificate").data.decode()
    assert 'id="cd-stage"' in page and "cert-design.js" in page
    assert admin.get(f"/students/forms/{form_id}/certificate/preview.png").data[:4] == b"\x89PNG"
    layout = {"name_x": "0.5", "name_y": "0.5", "name_size": "38", "name_font": "PlayfairDisplay", "name_color": "#7b2fbe",
              "name_align": "center", "name_max_w": "0.6", "name_bold": "on", "name_italic": "on",
              "code_x": "0.08", "code_y": "0.95", "code_size": "11", "code_font": "Montserrat", "code_color": "#333333",
              "code_align": "left", "code_max_w": "0.4", "code_prefix": "Certificate ID: ", "show_code": "on"}
    assert admin.post(f"/students/forms/{form_id}/certificate", data={"action": "layout", **layout}).status_code == 302
    sample = admin.get(f"/students/forms/{form_id}/certificate/sample.pdf?name=Test+Student&code=FYN-26-9999")
    assert sample.mimetype == "application/pdf"
    text = _pdf_text(sample.data)
    assert "CERTIFICATE OF PARTICIPATION" in text and "Test Student" in text and "FYN-26-9999" in text
    # wrong file type is refused
    bad = admin.post(f"/students/forms/{form_id}/certificate", data={
        "action": "upload", "design": (io.BytesIO(b"not a pdf"), "x.pdf")}, content_type="multipart/form-data",
        follow_redirects=True)
    assert b"Unsupported file type" in bad.data

    # 4. send 1 now, the rest later; students without an email are counted separately
    page = admin.get(f"/students/forms/{form_id}/send").data.decode()
    assert "Remaining (not sent)" in page and "1 without an email address" in page
    before = len(outbox)
    res = admin.post(f"/students/forms/{form_id}/send", data={
        "action": "queue", "count": "1", "subject": "Your certificate – {event}",
        "message": "Dear {name},\n\nHere is your certificate {code}. Verify: {verify_link}", "include_failed": "on"})
    assert res.status_code == 302
    assert len(outbox) == before + 1
    mail = outbox[-1]
    assert mail["to"] == "anita@example.com" and mail["subject"].startswith("Your certificate – ")
    assert "Dear Anita Sharma" in mail["body"] and "/verify/FYN-" in mail["body"]
    name, size, mime = mail["attachments"][0]
    assert name.startswith("Certificate-FYN-") and name.endswith("Anita-Sharma.pdf") and mime == "application/pdf"
    with app.app_context():
        certs = {c.student_name: c for c in db.session.scalars(select(Certificate).where(Certificate.form_id == form_id))}
        assert certs["Anita Sharma"].email_status == "sent" and certs["Anita Sharma"].emailed_at
        assert certs["Kiran Kumar Reddy"].email_status == "not_sent"
        log = db.session.scalars(select(EmailLog).where(EmailLog.certificate_id == certs["Anita Sharma"].id)).one()
        assert log.kind == "certificate" and log.status == "sent"
    page = admin.get(f"/students/forms/{form_id}/send").data.decode()
    assert "Kiran Kumar Reddy" in page and "Not sent" in page

    # sending more than are left just sends what's left; nothing left → clear message
    admin.post(f"/students/forms/{form_id}/send", data={"action": "queue", "count": "50", "subject": "S {code}",
                                                        "message": "M {name}"})
    assert outbox[-1]["to"] == "kiran@example.com" and "Kiran Kumar Reddy" in _pdf_text(
        admin.get(f"/students/certificates/{certs['Kiran Kumar Reddy'].id}/pdf").data)
    again = admin.post(f"/students/forms/{form_id}/send", data={"action": "queue", "count": "5", "subject": "S",
                                                                "message": "M"}, follow_redirects=True)
    assert b"Nothing to send" in again.data

    # 5. the student downloads the certificate from the public verify page
    anon = app.test_client()
    cert_no = certs["Anita Sharma"].cert_no
    page = anon.get(f"/verify/{cert_no}").data.decode()
    assert "Download certificate" in page
    dl = anon.get(f"/verify/{cert_no}/download")
    assert dl.status_code == 200 and "Anita Sharma" in _pdf_text(dl.data)
    assert anon.get("/verify/FYN-00-0000/download").status_code == 404


def test_daily_limit_stops_batch_and_keeps_the_rest(app, admin, outbox):
    from app.models import Certificate, EmailLog, MailAccount
    from app.services import certificates as cs
    from tests.test_step17_mail import _add_account, _cleanup
    form_id, _ = _make_form(app, admin, title="Quota batch")
    csv_data = "Name,Email\n" + "".join(f"Student {i},s{i}@example.com\n" for i in range(4))
    try:
        _add_account(admin, "limited@mail.example.com", 2, default=True)
        with app.test_request_context():
            from app.models import RegForm, User
            form = db.session.get(RegForm, form_id)
            actor = db.session.scalars(select(User).where(User.email == "roshan@example.com")).one()
            from app.services import students as svc
            header, rows = svc.read_csv(csv_data.encode())
            svc.import_rows(form, header, rows, name_col=0, email_col=1, phone_col=None, approve_all=True, actor=actor)
            db.session.commit()
            from app.services.certificates import save_design
            from werkzeug.datastructures import FileStorage
            save_design(form, FileStorage(io.BytesIO(_design_pdf()), filename="d.pdf"), actor)
            db.session.commit()
            acc = db.session.scalars(select(MailAccount)).one()
            try:
                cs.queue(form, count=4, account_id=acc.id, subject="S", message="M", actor=actor)
            except cs.CertError as exc:
                assert "only 2 more" in str(exc)
            # without choosing, the batch runs until the quota is used and the rest go back to "not sent"
            cs.queue(form, count=4, subject="S", message="M", actor=actor)
            db.session.commit()
            cs.start_worker(form.id, actor.id)
            states = sorted(c.email_status for c in db.session.scalars(select(Certificate)
                                                                         .where(Certificate.form_id == form_id)))
            assert states == ["not_sent", "not_sent", "sent", "sent"]
            assert cs.send_counts(form_id)["remaining"] == 2
            ids = [c.id for c in db.session.scalars(select(Certificate).where(Certificate.form_id == form_id))]
            db.session.execute(EmailLog.__table__.delete().where(EmailLog.certificate_id.in_(ids)))
            db.session.commit()
    finally:
        _cleanup(app)


def test_layout_values_are_sanitised(app):
    from app.services.certificates import _clean_box, DEFAULT_LAYOUT
    box = _clean_box({"x": "5", "y": "-1", "size": "9999", "font": "Comic", "color": "red", "align": "middle",
                      "bold": True}, DEFAULT_LAYOUT["name"])
    assert (box["x"], box["y"], box["size"], box["font"], box["color"], box["align"], box["bold"]) == (
        1.0, 0.0, 300, DEFAULT_LAYOUT["name"]["font"], DEFAULT_LAYOUT["name"]["color"], "center", True)
