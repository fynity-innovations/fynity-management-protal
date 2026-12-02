"""Branded emails with history (invoices, welcome / agreement mails) and feedback forms with shared summaries."""
from __future__ import annotations

import io
import re
import uuid

from sqlalchemy import select

from app.extensions import db
from tests.conftest import login
from tests.test_step5_invoices import _save, _standalone
from tests.test_step6_people import PDF, register
from tests.test_step9_changes import _approve, admin  # noqa: F401  (fixture)


def _trainer(app, admin, outbox):
    _, email, app_id = register(app, admin, outbox, token="signup")
    emp = _approve(app, admin, outbox, app_id)
    me = app.test_client()
    login(me, email)
    return emp, me


# ------------------------------------------------------------------ email

def test_welcome_email_with_acknowledgement_and_history(app, admin, outbox):
    from app.models import EmailLog
    emp, _ = _trainer(app, admin, outbox)
    page = admin.get(f"/mail/compose?employee_id={emp.id}&kind=welcome").data.decode()
    assert "Welcome to" in page and emp.email in page and "Acknowledge" in page
    res = admin.post(f"/mail/compose?employee_id={emp.id}", data={
        "kind": "welcome", "to": emp.email, "cc": "", "subject": "Welcome to Fynity!",
        "message": "Dear Trainer,\n\nCongratulations and welcome.", "request_ack": "y",
        "files": (io.BytesIO(PDF), "handbook.pdf")}, content_type="multipart/form-data")
    assert res.status_code == 302 and f"/employees/{emp.id}" in res.headers["Location"]
    mail = outbox[-1]
    assert mail["to"] == emp.email and mail["subject"] == "Welcome to Fynity!"
    assert "cid:fynity-logo" in mail["html"] and "Acknowledge receipt" in mail["html"]
    assert "Congratulations and welcome." in mail["body"]
    assert [a[0] for a in mail["attachments"]] == ["handbook.pdf"]
    with app.app_context():
        log = db.session.scalars(select(EmailLog).where(EmailLog.employee_id == emp.id, EmailLog.trigger == "manual")).one()
        token = log.ack_token
        assert log.status == "sent" and log.ack_requested
    assert b"Awaiting acknowledgement" in admin.get(f"/employees/{emp.id}?tab=emails").data

    anon = app.test_client()
    assert b"Yes, I acknowledge" in anon.get(f"/ack/{token}").data
    assert b"You acknowledged" in anon.post(f"/ack/{token}").data
    assert "Acknowledged" in admin.get(f"/employees/{emp.id}?tab=emails").data.decode()
    assert anon.get("/ack/nope").status_code == 404


def test_issuing_invoice_offers_email_and_logs_on_client(app, admin, outbox):
    url, data = _standalone(app, admin)
    inv_id = _save(admin, url, data)
    res = admin.post(f"/invoices/{inv_id}/issue")
    assert "/mail/compose?invoice_id=" in res.headers["Location"]
    page = admin.get(res.headers["Location"]).data.decode()
    assert "Invoice FYN" in page and "Skip for now" in page and 'name="attach_main"' in page
    subject = re.search(r'id="subject"[^>]*value="([^"]+)"', page).group(1)
    res = admin.post(f"/mail/compose?invoice_id={inv_id}", data={
        "kind": "invoice", "to": "accounts@client.example.com", "cc": "", "subject": subject,
        "message": "Dear Sir,\n\nPlease find the invoice attached.", "attach_main": "y"})
    assert res.status_code == 302
    mail = outbox[-1]
    assert mail["attachments"][0][0].endswith(".pdf") and "Amount payable" in mail["html"]
    from app.models import Invoice
    with app.app_context():
        client_id = db.session.get(Invoice, uuid.UUID(inv_id)).client_id
    assert subject in admin.get(f"/invoices/{inv_id}").data.decode()
    assert subject in admin.get(f"/clients/{client_id}").data.decode()


def test_agreement_email_attaches_signed_copy(app, admin, outbox):
    emp, _ = _trainer(app, admin, outbox)
    admin.post(f"/agreements/employee/{emp.id}", data={
        "title": "Trainer agreement", "agreement_no": "", "status": "signed", "signed_on": "2026-08-01",
        "valid_from": "", "valid_until": "", "amount": "", "payment_terms": "", "terms": "", "notes": "",
        "file": (io.BytesIO(PDF), "agreement.pdf")}, content_type="multipart/form-data")
    page = admin.get(f"/mail/compose?employee_id={emp.id}&kind=agreement").data.decode()
    assert "Signed agreement copy" in page
    admin.post(f"/mail/compose?employee_id={emp.id}", data={
        "kind": "agreement", "to": emp.email, "cc": "", "subject": "Your agreement", "message": "Please read.",
        "attach_main": "y", "request_ack": "y"})
    assert outbox[-1]["attachments"][0][0] == "agreement.pdf"


def test_compose_validates(admin):
    assert admin.get("/mail/compose?invoice_id=not-a-uuid").status_code == 404
    page = admin.post("/mail/compose", data={"kind": "custom", "to": "nobody", "cc": "", "subject": "Hi",
                                             "message": "Hello"}, follow_redirects=True).data
    assert b"recipient" in page


# ------------------------------------------------------------------ feedback

def _questions():
    return {"q-0-id": "", "q-0-delete": "0", "q-0-label": "Overall rating", "q-0-kind": "rating", "q-0-required": "y",
            "q-0-options": "", "q-0-help": "", "overall": "0",
            "q-1-id": "", "q-1-delete": "0", "q-1-label": "Would you recommend?", "q-1-kind": "yesno",
            "q-1-options": "", "q-1-help": "",
            "q-2-id": "", "q-2-delete": "0", "q-2-label": "Best part", "q-2-kind": "choice",
            "q-2-options": "Labs\nTheory\nProjects", "q-2-help": "",
            "q-3-id": "", "q-3-delete": "0", "q-3-label": "Comments", "q-3-kind": "paragraph",
            "q-3-options": "", "q-3-help": ""}


def test_feedback_form_link_responses_stats_and_share(app, admin, outbox):
    from app.models import FeedbackForm, FeedbackQuestion
    emp, me = _trainer(app, admin, outbox)
    assert b"What is this feedback about?" in admin.get("/feedback/new").data
    page = admin.get("/feedback/new?target_type=trainer").data.decode()
    assert "Subject knowledge" in page and "Headline rating" in page          # default questions pre-filled

    res = admin.post("/feedback/new", data={"target_type": "trainer", "audience": "students", "identity": "optional",
                                            "title": "Python batch – trainer feedback", "intro": "",
                                            "employee_id": str(emp.id), "engagement_id": "", "closes_on": "",
                                            "thank_you": "", **_questions()})
    assert res.status_code == 302, res.data[:500]
    with app.app_context():
        form = db.session.scalars(select(FeedbackForm).where(FeedbackForm.title.like("Python batch%"))).one()
        qs = {q.label: str(q.id) for q in db.session.scalars(select(FeedbackQuestion).where(FeedbackQuestion.form_id == form.id))}
        token, form_id = form.token, form.id
    results = admin.get(f"/feedback/{form_id}?tab=share").data.decode()
    assert f"/f/{token}" in results and "Copy link" in results

    anon = app.test_client()
    pub = anon.get(f"/f/{token}").data.decode()
    assert "Python batch" in pub and "star-input" in pub
    csrf = re.search(r'name="csrf_token" type="hidden" value="([^"]+)"', pub)
    base = {"csrf_token": csrf.group(1)} if csrf else {}
    bad = anon.post(f"/f/{token}", data={**base, "respondent_name": "Ravi"}).data.decode()
    assert "This question is required" in bad
    for name, stars, rec, best, txt in (("Ravi", "5", "yes", "Labs", "Loved the labs"),
                                        ("Sita", "4", "yes", "Projects", "More practice please"),
                                        ("", "3", "no", "Theory", "")):
        ok = anon.post(f"/f/{token}", data={**base, "respondent_name": name, f"a-{qs['Overall rating']}": stars,
                                            f"a-{qs['Would you recommend?']}": rec, f"a-{qs['Best part']}": best,
                                            f"a-{qs['Comments']}": txt}).data.decode()
        assert "Thank you!" in ok
    summary = admin.get(f"/feedback/{form_id}").data.decode()
    assert "4.0" in summary and "67%" in summary and "Loved the labs" in summary and ">3<" in summary
    assert "Sita" in admin.get(f"/feedback/{form_id}?tab=responses").data.decode()
    csv_ = admin.get(f"/feedback/{form_id}/export.csv").data.decode("utf-8-sig")
    assert "Overall rating" in csv_ and "Loved the labs" in csv_
    assert "Python batch" in admin.get("/feedback/").data.decode()

    # share an approved summary → the trainer sees ratings + note, not the comments
    assert admin.post(f"/feedback/{form_id}/share", data={"employee_ids": [str(emp.id)],
                                                          "note": "Great hands-on sessions!"}).status_code == 302
    mine = me.get("/me/feedback").data.decode()
    assert "Python batch" in mine and "Great hands-on sessions!" in mine and "4.0" in mine
    assert "Loved the labs" not in mine and "Ravi" not in mine
    assert me.get(f"/feedback/{form_id}").status_code in (302, 403)

    # removing an answered question keeps it (archived) so old answers stay readable
    edit = _questions()
    edit.update({"q-0-id": qs["Overall rating"], "q-1-id": qs["Would you recommend?"], "q-2-id": qs["Best part"],
                 "q-3-id": qs["Comments"], "q-3-delete": "1"})
    admin.post(f"/feedback/{form_id}/edit", data={"target_type": "trainer", "audience": "students",
                                                  "identity": "optional", "title": "Python batch – trainer feedback",
                                                  "intro": "", "employee_id": str(emp.id), "engagement_id": "",
                                                  "closes_on": "", "thank_you": "", **edit})
    with app.app_context():
        q = db.session.get(FeedbackQuestion, uuid.UUID(qs["Comments"]))
        assert q is not None and q.archived_at is not None
    assert "Comments" not in anon.get(f"/f/{token}").data.decode()

    # closing the form
    admin.post(f"/feedback/{form_id}/status", data={"status": "closed"})
    assert b"no longer accepting" in anon.get(f"/f/{token}").data


def test_feedback_validation_and_public_404(app, admin):
    res = admin.post("/feedback/new", data={"target_type": "workshop", "audience": "students", "identity": "optional",
                                            "title": "No workshop chosen", "engagement_id": "", "employee_id": "",
                                            "closes_on": "", "thank_you": "", "intro": "", **_questions()},
                     follow_redirects=True)
    assert b"Choose which workshop" in res.data
    assert app.test_client().get("/f/does-not-exist").status_code == 404
