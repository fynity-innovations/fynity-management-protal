"""Mail accounts (daily limits), automatic-email switches, the Mail history page and automatic invoice emails."""
from __future__ import annotations

from sqlalchemy import delete, select

from app.extensions import db
from tests.test_step5_invoices import _save, _standalone
from tests.test_step9_changes import admin  # noqa: F401  (fixture)


def _cleanup(app):
    from app.models import EmailLog, MailAccount, MailRule
    with app.app_context():
        db.session.execute(EmailLog.__table__.update().values(account_id=None))
        db.session.execute(delete(MailAccount))
        db.session.execute(delete(MailRule))
        db.session.commit()


def _add_account(admin, email, limit, default=False):
    data = {"label": email.split("@")[0], "from_name": "Fynity Innovations", "from_email": email,
            "smtp_username": "abc@smtp-brevo.com", "smtp_password": "xsmtpsib-key", "smtp_host": "smtp-relay.brevo.com",
            "smtp_port": "587", "daily_limit": str(limit), "is_active": "y"}
    if default:
        data["is_default"] = "y"
    res = admin.post("/settings/mail-accounts/new", data=data)
    import re
    assert res.status_code == 302, re.findall(r"class=\"error\">([^<]+)|flash-error\">([^<]+)", res.data.decode())


def test_accounts_rotate_when_daily_limit_is_reached(app, admin, outbox):
    from app.models import EmailLog, MailAccount
    from app.security.crypto import decrypt
    from app.services import outbox as ob
    try:
        _add_account(admin, "first@mail.example.com", 2, default=True)
        _add_account(admin, "second@mail.example.com", 1)
        page = admin.get("/settings/mail-accounts").data.decode()
        assert "first@mail.example.com" in page and "second@mail.example.com" in page and "xsmtpsib-key" not in page
        with app.test_request_context():
            acc = db.session.scalars(select(MailAccount).where(MailAccount.from_email == "first@mail.example.com")).one()
            assert acc.is_default and decrypt(acc.smtp_password_enc) == "xsmtpsib-key"
            logs = [ob.send(to=f"p{i}@example.com", subject="Hi", message="Hello there", trigger="auto",
                            category="task") for i in range(4)]
            db.session.commit()
            assert [l.status for l in logs] == ["sent", "sent", "sent", "failed"]
            assert [l.from_addr.split("<")[1][:-1] for l in logs[:3]] == ["first@mail.example.com"] * 2 + ["second@mail.example.com"]
            assert "daily limit" in logs[3].error
            assert outbox[-1]["from"] == "Fynity Innovations <second@mail.example.com>"
            # choosing an account that is full is refused with a clear reason
            full = ob.send(to="x@example.com", subject="Hi", message="Hello", account_id=acc.id)
            assert full.status == "failed" and "first@mail.example.com" in full.error
            db.session.execute(delete(EmailLog).where(EmailLog.to_addr.like("p%@example.com")))
            db.session.commit()
    finally:
        _cleanup(app)


def test_switched_off_category_is_logged_as_skipped_and_listed(app, admin, outbox):
    from app.models import EmailLog
    from app.services import outbox as ob
    try:
        form = {f"rule-{c}": "on" for c in ob.CATEGORIES if c != "task"}
        assert admin.post("/settings/automatic-emails", data=form).status_code == 302
        page = admin.get("/settings/automatic-emails").data.decode()
        assert 'name="rule-task" value="on"  aria-label' in page or 'name="rule-task" value="on" aria-label' in page
        before = len(outbox)
        with app.test_request_context():
            log = ob.send(to="skip-me@example.com", subject="Task for you", message="Hello", trigger="auto",
                          category="task")
            manual = ob.send(to="manual@example.com", subject="By hand", message="Hello", category="task")
            db.session.commit()
            assert log.status == "skipped" and "switched off" in log.error
            assert manual.status == "sent"            # a person pressing Send is never blocked
        assert len(outbox) == before + 1
        page = admin.get("/mail/").data.decode()
        assert "skip-me@example.com" in page and "Skipped" in page and "manual@example.com" in page
        only = admin.get("/mail/?status=skipped").data.decode()
        assert "skip-me@example.com" in only and "manual@example.com" not in only
        assert "skip-me@example.com" in admin.get("/mail/?q=skip-me&date=all").data.decode()
        assert "skip-me@example.com" not in admin.get("/mail/?date=2020-01-01").data.decode()
        assert admin.get("/mail/?date=bad&status=nope&kind=x&account=zzz&page=-3").status_code == 200
        with app.app_context():
            db.session.execute(delete(EmailLog).where(EmailLog.to_addr.in_(("skip-me@example.com",
                                                                             "manual@example.com"))))
            db.session.commit()
    finally:
        _cleanup(app)


def test_invoice_is_emailed_automatically_on_issue(app, admin, outbox):
    from app.models import EmailLog, Invoice
    url, data = _standalone(app, admin, bill_to_email="accounts@client.example.com")
    inv_id = _save(admin, url, data)
    res = admin.post(f"/invoices/{inv_id}/issue", data={})
    assert res.status_code == 302 and f"/invoices/{inv_id}" in res.headers["Location"]
    mail = outbox[-1]
    assert mail["to"] == "accounts@client.example.com" and mail["attachments"][0][0].endswith(".pdf")
    with app.app_context():
        inv = db.session.get(Invoice, inv_id)
        log = db.session.scalars(select(EmailLog).where(EmailLog.invoice_id == inv.id)).one()
        assert (log.trigger, log.category, log.status) == ("auto", "invoice", "sent")


def test_light_email_has_one_logo_and_no_emoji(app, outbox):
    from app.services import outbox as ob
    with app.test_request_context():
        ob.send(to="look@example.com", subject="Plain", message="Hello\n\nSecond paragraph", button=("Open", "https://x"))
        db.session.rollback()
    html = outbox[-1]["html"]
    assert html.count("cid:") == 1 and "linear-gradient" not in html and "Second paragraph" in html
