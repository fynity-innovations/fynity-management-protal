"""Outgoing email transport.

MAIL_BACKEND:
  console → message is written to the app log (local development; copy the link from `docker compose logs web`)
  memory  → kept in app.extensions['mail_outbox'] (tests)
  smtp    → sent through a mail account from Settings → Mail accounts (Brevo SMTP), or, when none is set up,
            MAIL_SERVER / MAIL_PORT / MAIL_USERNAME / MAIL_PASSWORD from the environment.

Every email is logged in email_messages by services/outbox.py; use outbox.send / outbox.send_plain, not this
module, so it shows up in the Mail history.
Emails never contain salary, identity or bank data — only links back to the portal (PRD §17.3).
"""
from __future__ import annotations

import smtplib
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from flask import current_app


def send_email(to: str, subject: str, template: str, attachments: list[tuple[str, bytes, str]] | None = None,
               cc: str | None = None, **context) -> None:
    """Plain-text system email (password links, codes, application results). Logged in the Mail history."""
    from flask import render_template
    from app.services import outbox
    body = render_template(f"email/{template}.txt", **context)
    log = outbox.send_plain(to=to, subject=subject, body=body, template=template, attachments=attachments, cc=cc)
    if log is not None and log.status == "failed":
        raise RuntimeError(log.error)          # callers show "couldn't send", as before


def sender_for(account) -> str:
    if account is not None:
        return formataddr((account.from_name, account.from_email))
    return current_app.config.get("MAIL_FROM", "Fynity Portal <no-reply@fynityinnovations.com>")


def deliver(to: str, subject: str, body: str, *, html: str | None = None,
            attachments: list[tuple[str, bytes, str]] | None = None, cc: str | None = None,
            inline: list[tuple[str, bytes, str]] | None = None, reply_to: str | None = None,
            account=None) -> None:
    """Send one message. account: a MailAccount (or None for the environment settings). Raises on failure."""
    app = current_app
    backend = app.config.get("MAIL_BACKEND", "console")
    sender = sender_for(account)
    attachments = attachments or []

    if backend == "memory":
        app.extensions.setdefault("mail_outbox", []).append(
            {"to": to, "cc": cc, "from": sender, "subject": subject, "body": body, "html": html,
             "attachments": [(n, len(d), m) for n, d, m in attachments]})
        return
    if backend == "console":
        app.logger.warning("EMAIL (console backend)\nFrom: %s\nTo: %s\nCc: %s\nSubject: %s\nAttachments: %s\n\n%s",
                           sender, to, cc, subject, ", ".join(n for n, _, _ in attachments) or "none", body)
        return

    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, subject
    msg["Message-ID"] = make_msgid(domain=(account.from_email if account else sender).rsplit("@", 1)[-1].strip(">"))
    if cc:
        msg["Cc"] = cc
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
        html_part = msg.get_payload()[-1]
        for cid, data, mime in inline or []:
            maintype, _, subtype = mime.partition("/")
            html_part.add_related(data, maintype=maintype, subtype=subtype, cid=f"<{cid}>")
    for name, data, mime in attachments:
        maintype, _, subtype = mime.partition("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)

    if account is not None:
        from app.security.crypto import decrypt
        host, port = account.smtp_host, int(account.smtp_port or 587)
        user, password, tls = account.smtp_username, decrypt(account.smtp_password_enc) or "", True
    else:
        host, port = app.config["MAIL_SERVER"], int(app.config.get("MAIL_PORT", 587))
        user, password, tls = app.config.get("MAIL_USERNAME"), app.config.get("MAIL_PASSWORD"), \
            app.config.get("MAIL_USE_TLS", True)
    if not host:
        raise RuntimeError("No mail account is set up. Add one under Settings → Mail accounts.")
    if port == 465:
        smtp_cls = smtplib.SMTP_SSL
    else:
        smtp_cls = smtplib.SMTP
    with smtp_cls(host, port, timeout=20) as smtp:
        if smtp_cls is smtplib.SMTP and tls:
            smtp.starttls()
        if user:
            smtp.login(user, password)
        smtp.send_message(msg)


def test_connection(account) -> None:
    """Log in to the account's SMTP server without sending anything. Raises with the server's reason."""
    from app.security.crypto import decrypt
    if current_app.config.get("MAIL_BACKEND") != "smtp":
        return
    port = int(account.smtp_port or 587)
    smtp_cls = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
    with smtp_cls(account.smtp_host, port, timeout=20) as smtp:
        if smtp_cls is smtplib.SMTP:
            smtp.starttls()
        smtp.login(account.smtp_username, decrypt(account.smtp_password_enc) or "")
