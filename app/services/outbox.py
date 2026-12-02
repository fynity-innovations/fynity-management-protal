"""Branded emails from the portal, with attachments and a history on every record they concern.

Admins write the subject and message (sensible defaults are pre-filled for each kind). The email is sent as a
professional HTML mail with the Fynity logo plus a plain-text version, and logged in email_messages linked to
the client / project / employee / invoice / payslip, so the history shows up on each of those pages.
An email can ask the recipient to acknowledge it: the button leads to a public page that records the time.
"""
from __future__ import annotations

import secrets
from datetime import datetime, time
from pathlib import Path

from flask import current_app, render_template
from sqlalchemy import func, or_, select

from app.extensions import db
from app.models import EmailLog, Employee, File, Invoice, MailAccount, MailRule, Payslip
from app.services import audit
from app.services.mailer import deliver, sender_for
from app.services.storage import read_bytes
from app.utils.dates import IST, today_ist

# Types an admin can pick when writing an email by hand (Mail → Compose).
KIND_LABELS = {"invoice": "Invoice", "payslip": "Payslip", "welcome": "Welcome", "agreement": "Agreement",
               "feedback": "Feedback request", "custom": "Message"}
# Every kind, for the Mail history.
ALL_KIND_LABELS = {**KIND_LABELS, "feedback": "Feedback", "invite": "Registration invite",
                   "registration": "Registration", "certificate": "Certificate", "task": "Task",
                   "meeting": "Meeting", "assignment": "Assignment", "notification": "Notification",
                   "reminder": "Reminder", "account": "Sign-in & security"}
MAX_ATTACH = 15 * 1024 * 1024

# Automatic emails that can be switched on / off in Settings → Automatic emails.
# code: (label, what it sends)
CATEGORIES: dict[str, tuple[str, str]] = {
    "employee_invite": ("Employee registration invites",
                        "The invitation with the “Start registration” button when you invite a new employee."),
    "employee_welcome": ("Welcome on approval",
                         "Welcome email with the employee ID when an application is approved."),
    "application": ("Application updates", "Tells an applicant when their registration is turned down."),
    "task": ("Tasks", "New task assigned, and task completed / ready for review."),
    "meeting": ("Meetings", "Meeting invitations with the calendar (.ics) file."),
    "trainer_assignment": ("Workshop & project assignments",
                           "Tells a trainer / member when they're added to a project, workshop, program or event."),
    "invoice": ("Invoices", "Emails the invoice PDF to the client as soon as it is issued."),
    "payslip": ("Payslips", "Emails the payslip PDF to the employee when it is published."),
    "salary_paid": ("Salary paid", "Tells the employee when you mark their salary as paid."),
    "student_registration": ("Student registration confirmations",
                             "Thank-you email with a copy of the details a student submitted."),
    "feedback": ("Feedback", "Tells a trainer when a feedback summary is shared with them."),
    "leave_attendance": ("Leave & working days", "Leave decisions and working-day approvals / corrections."),
    "claims": ("Expense claims", "Claim approved / rejected / reimbursed."),
    "announcement": ("Announcements", "Announcements sent to employees."),
    "admin_alerts": ("Alerts to founders",
                     "New registrations, claims and leave waiting for approval."),
    "reminders": ("Daily reminders", "Payments due, overdue invoices, workshops tomorrow, overdue tasks."),
}
# In-app notification type → category (for the email that goes with it).
NOTIFY_CATEGORY = {
    "task_assigned": "task", "task_completed": "task", "task_overdue": "reminders",
    "meeting": "meeting", "assignment": "trainer_assignment",
    "payslip_published": "payslip", "feedback": "feedback",
    "leave_requested": "admin_alerts", "leave_approved": "leave_attendance", "leave_rejected": "leave_attendance",
    "leave_cancelled": "leave_attendance", "attendance": "leave_attendance",
    "attendance_correction": "admin_alerts", "claim_submitted": "admin_alerts",
    "claim_approved": "claims", "claim_rejected": "claims", "claim_reimbursed": "claims",
    "application_submitted": "admin_alerts", "announcement": "announcement",
    "payment_due": "reminders", "invoice_overdue": "reminders", "engagement_ending": "reminders",
    "workshop_tomorrow": "reminders", "claims_waiting": "reminders", "payslip_not_generated": "reminders",
}
# Plain-text system templates (mailer.send_email) → (kind, category, hide the body in the history?)
TEMPLATE_KINDS = {
    "password_setup": ("account", None, True), "password_reset": ("account", None, True),
    "otp": ("account", None, True), "application_rejected": ("registration", "application", False),
}


class OutboxError(ValueError):
    pass


def company():
    from app.services.invoices import company as _c
    return _c()


def _first(name: str | None) -> str:
    return (name or "").split()[0] if name else ""


# ------------------------------------------------------------------ defaults per kind

def preset(kind: str, *, invoice: Invoice | None = None, payslip: Payslip | None = None, employee=None,
           name: str | None = None, extra: dict | None = None) -> tuple[str, str]:
    """Default subject and message the admin can edit before sending."""
    c = company()
    org = c.display_name or c.legal_name
    hi = f"Dear {name}," if name else "Dear Sir / Madam,"
    if kind == "invoice" and invoice is not None:
        due = f" by {invoice.due_date:%d-%m-%Y}" if invoice.due_date else ""
        return (f"Invoice {invoice.invoice_no} from {c.legal_name}",
                f"{hi}\n\nPlease find attached invoice {invoice.invoice_no} for "
                f"{(extra or {}).get('about') or 'our services'}. We request you to kindly arrange the payment{due}.\n\n"
                "The bank details for the transfer are printed on the invoice. Please share the transaction "
                "reference once the payment is made.\n\nThank you for your continued trust in us.")
    if kind == "payslip" and payslip is not None:
        month = f"{payslip.period_start:%B %Y}"
        return (f"Your payslip for {month} – {org}",
                f"{hi}\n\nPlease find attached your payslip for {month}. You can also view and download all your "
                "payslips anytime from the Fynity Portal under “My payslips”.\n\n"
                "If anything looks incorrect, please reply to this email.")
    if kind == "welcome":
        return (f"Welcome to {org}, {_first(name)}" if name else f"Welcome to {org}",
                f"{hi}\n\nCongratulations and a very warm welcome to {org}! We are delighted to have you on the team.\n\n"
                "Your portal account is ready. Sign in to see your profile, mark your working days, view your "
                "assignments, payslips and expense claims – all in one place.\n\n"
                "We look forward to doing great work together.")
    if kind == "agreement":
        return (f"Your agreement with {c.legal_name}",
                f"{hi}\n\nPlease find attached your agreement with {c.legal_name}. Kindly go through the terms, "
                "and acknowledge this email to confirm you have received and read it.\n\n"
                "If you have any questions about the agreement, just reply to this email.")
    if kind == "feedback" and extra:
        return (f"We'd love your feedback: {extra.get('title', '')}",
                f"{hi}\n\nThank you for being part of {extra.get('title', 'our programme')}. "
                "It will take just two minutes to share your feedback using the button below – it helps us improve.\n\n"
                "Thank you!")
    return ("", f"{hi}\n\n")


# ------------------------------------------------------------------ attachments for a record

def invoice_attachment(inv: Invoice) -> tuple[str, bytes, str]:
    if inv.status in ("draft", "cancelled") or not inv.pdf_file_id:
        raise OutboxError("Only issued invoices can be emailed.")
    return (f"{inv.invoice_no}.pdf", read_bytes(db.session.get(File, inv.pdf_file_id)), "application/pdf")


def payslip_attachment(p: Payslip) -> tuple[str, bytes, str]:
    if p.status not in ("published", "paid"):
        raise OutboxError("Publish the payslip before emailing it.")
    from app.services.payroll import render_pdf
    data = read_bytes(db.session.get(File, p.pdf_file_id)) if p.pdf_file_id else render_pdf(p)
    return (f"{p.payslip_no or 'payslip'}.pdf", data, "application/pdf")


def file_attachment(file_id) -> tuple[str, bytes, str] | None:
    f = db.session.get(File, file_id) if file_id else None
    if f is None or f.deleted_at is not None:
        return None
    return (f.original_name, read_bytes(f), f.mime_type)


# ------------------------------------------------------------------ send

def _logos() -> list[tuple[str, bytes, str]]:
    """Inline image for the HTML email: the logo in the header (one small image keeps mails out of spam)."""
    out = []
    for cid, name in (("fynity-logo", "fynity-logo.png"),):
        p = Path(current_app.static_folder) / "img" / name
        if p.exists():
            out.append((cid, p.read_bytes(), "image/png"))
    return out


# ------------------------------------------------------------------ automatic-email switches

def is_enabled(category: str | None) -> bool:
    if not category:
        return True
    rule = db.session.get(MailRule, category)
    return True if rule is None else rule.enabled


def set_rules(enabled_codes: set[str], actor) -> None:
    for code in CATEGORIES:
        rule = db.session.get(MailRule, code)
        on = code in enabled_codes
        if rule is None:
            db.session.add(MailRule(code=code, enabled=on, updated_by=getattr(actor, "id", None)))
        elif rule.enabled != on:
            rule.enabled, rule.updated_by = on, getattr(actor, "id", None)
    audit.record("update", "mail_rules", None, module="email", actor=actor, new={"on": sorted(enabled_codes)})


def rules() -> list[dict]:
    stored = {r.code: r for r in db.session.scalars(select(MailRule)).all()}
    return [{"code": c, "label": l, "help": h, "enabled": stored[c].enabled if c in stored else True}
            for c, (l, h) in CATEGORIES.items()]


# ------------------------------------------------------------------ mail accounts & daily limits

def _day_start(day=None) -> datetime:
    return datetime.combine(day or today_ist(), time.min, tzinfo=IST)


def sent_today(account_id) -> int:
    return db.session.scalar(select(func.count()).select_from(EmailLog).where(
        EmailLog.account_id == account_id, EmailLog.status == "sent", EmailLog.sent_at >= _day_start())) or 0


def accounts(active_only: bool = True) -> list[MailAccount]:
    stmt = select(MailAccount).order_by(MailAccount.is_default.desc(), MailAccount.label)
    if active_only:
        stmt = stmt.where(MailAccount.is_active.is_(True))
    return db.session.scalars(stmt).all()


def account_usage() -> list[dict]:
    """[{account, sent, limit, left}] for every active account, today."""
    out = []
    for a in accounts():
        n = sent_today(a.id)
        out.append({"account": a, "sent": n, "limit": a.daily_limit, "left": max(a.daily_limit - n, 0)})
    return out


class QuotaExhausted(OutboxError):
    pass


def pick_account(preferred_id=None) -> MailAccount | None:
    """The account to send from: the preferred one if it has quota left, else the default, else any other.

    None means "no accounts set up yet" (the environment settings are used). Raises QuotaExhausted when accounts
    exist but every one has reached its daily limit."""
    pool = accounts()
    if not pool:
        return None
    if preferred_id:
        chosen = next((a for a in pool if str(a.id) == str(preferred_id)), None)
        if chosen is not None:
            if sent_today(chosen.id) < chosen.daily_limit:
                return chosen
            raise QuotaExhausted(f"{chosen.from_email} has reached its daily limit of {chosen.daily_limit} emails.")
    for a in pool:
        if sent_today(a.id) < a.daily_limit:
            return a
    raise QuotaExhausted("Every mail account has reached its daily limit. The rest will go out tomorrow.")


def save_account(acc: MailAccount | None, data: dict, actor) -> MailAccount:
    from app.security.crypto import encrypt
    email = (data.get("from_email") or "").strip().lower()
    if not email or "@" not in email:
        raise OutboxError("Enter the sender email address (it must be a verified sender in Brevo).")
    if not (data.get("smtp_username") or "").strip():
        raise OutboxError("Enter the SMTP login from Brevo → SMTP & API.")
    dup = db.session.scalar(select(MailAccount).where(func.lower(MailAccount.from_email) == email,
                                                      MailAccount.id != (acc.id if acc else None)))
    if dup is not None:
        raise OutboxError(f"{email} is already added.")
    creating = acc is None
    if creating:
        if not data.get("smtp_password"):
            raise OutboxError("Enter the SMTP key from Brevo → SMTP & API.")
        acc = MailAccount(created_by=getattr(actor, "id", None))
        db.session.add(acc)
    acc.from_email = email
    acc.from_name = (data.get("from_name") or "").strip() or "Fynity Innovations"
    acc.label = (data.get("label") or "").strip() or email
    acc.smtp_host = (data.get("smtp_host") or "").strip() or "smtp-relay.brevo.com"
    acc.smtp_port = int(data.get("smtp_port") or 587)
    acc.smtp_username = data["smtp_username"].strip()
    if data.get("smtp_password"):
        acc.smtp_password_enc = encrypt(data["smtp_password"].strip())
    acc.daily_limit = int(data.get("daily_limit") or 300)
    acc.is_active = bool(data.get("is_active", True))
    acc.updated_by = getattr(actor, "id", None)
    acc.is_default = False
    db.session.flush()
    other_default = db.session.scalar(select(func.count()).select_from(MailAccount).where(
        MailAccount.is_default.is_(True), MailAccount.id != acc.id))
    if data.get("is_default") or not other_default:          # exactly one default at all times
        db.session.execute(MailAccount.__table__.update().where(MailAccount.id != acc.id).values(is_default=False))
        acc.is_default = True
        db.session.flush()
    audit.record("create" if creating else "update", "mail_account", acc.id, module="email", actor=actor,
                 new={"from_email": acc.from_email, "daily_limit": acc.daily_limit, "default": acc.is_default,
                      "active": acc.is_active})
    return acc


# ------------------------------------------------------------------ send

def _skip(log: EmailLog, reason: str) -> EmailLog:
    log.status, log.error = "skipped", reason
    return log


def _attempt(log: EmailLog, send_fn, account_id=None) -> None:
    """Pick an account, deliver, and record the outcome on the log (never raises for delivery problems)."""
    try:
        acc = pick_account(account_id)
    except QuotaExhausted as exc:
        log.status, log.error = "failed", str(exc)
        return
    log.account_id = acc.id if acc else None
    log.from_addr = sender_for(acc)
    try:
        send_fn(acc)
    except Exception as exc:                                   # SMTP down, bad address, wrong key …
        log.status, log.error = "failed", _friendly(exc)
        current_app.logger.warning("Email to %s failed: %s", log.to_addr, exc)
    else:
        log.status, log.error = "sent", None


def _friendly(exc: Exception) -> str:
    msg = str(exc)
    if "535" in msg or "Authentication" in msg:
        return "The mail server refused the login. Check the SMTP login and key in Settings → Mail accounts."
    if "550" in msg or "553" in msg or "Recipient" in msg:
        return f"The recipient address was rejected: {msg[:300]}"
    if "sender" in msg.lower() and "valid" in msg.lower():
        return "The sender address isn't verified in Brevo. Verify it under Brevo → Senders."
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)) and not msg.startswith("("):
        return f"Couldn't reach the mail server ({msg[:200] or type(exc).__name__}). Try again later."
    return msg[:500] or type(exc).__name__


def send(*, to: str, subject: str, message: str, kind: str = "custom", cc: str | None = None,
         attachments: list[tuple[str, bytes, str]] | None = None, request_ack: bool = False,
         facts: list[tuple[str, str]] | None = None, button: tuple[str, str] | None = None,
         facts_title: str | None = None, badge: str | None = None,
         recipient_name: str | None = None, actor=None, trigger: str = "manual", category: str | None = None,
         account_id=None, **links) -> EmailLog:
    """Send a portal email and log it. links: client_id / engagement_id / employee_id / invoice_id / payslip_id.

    trigger='auto' + category: skipped (and logged as such) when that category is switched off in Settings.
    Never raises for a delivery problem: the log is saved as 'failed' with the reason, so the caller can show it."""
    to = (to or "").strip()
    if not to or "@" not in to:
        raise OutboxError("Enter the recipient's email address.")
    if not (subject or "").strip() or not (message or "").strip():
        raise OutboxError("Write a subject and a message.")
    attachments = attachments or []
    if sum(len(d) for _, d, _ in attachments) > MAX_ATTACH:
        raise OutboxError("Attachments are too large (15 MB in total at most).")

    log = EmailLog(kind=kind, trigger=trigger, category=category, to_addr=to, cc=(cc or "").strip() or None,
                   subject=subject.strip(), message=message.strip(),
                   attachments=[{"name": n, "size": len(d)} for n, d, _ in attachments],
                   ack_requested=request_ack, ack_token=secrets.token_urlsafe(24) if request_ack else None,
                   sent_by=getattr(actor, "id", None), **{k: v for k, v in links.items() if v})
    db.session.add(log)
    db.session.flush()

    if trigger == "auto" and not is_enabled(category):
        _skip(log, f"Not sent: automatic emails for “{CATEGORIES.get(category, (category,))[0]}” are switched off.")
    else:
        c = company()
        from app.utils.params import absolute_url
        ack_url = absolute_url("public.ack", token=log.ack_token) if request_ack else None
        ctx = dict(company=c, subject=log.subject,
                   paragraphs=[p.strip() for p in log.message.split("\n\n") if p.strip()],
                   message=log.message, facts=facts or [], facts_title=facts_title, button=button, ack_url=ack_url,
                   attachments=[n for n, _, _ in attachments],
                   kind_label=badge or ALL_KIND_LABELS.get(kind, "Message"),
                   sender=getattr(actor, "full_name", None))
        html = render_template("email/branded.html", **ctx)
        text = render_template("email/branded.txt", **ctx)
        _attempt(log, lambda acc: deliver(log.to_addr, log.subject, text, html=html, attachments=attachments,
                                          cc=log.cc, inline=_logos() or None, reply_to=c.email or None,
                                          account=acc), account_id)
    audit.record("email", kind, links.get("invoice_id") or links.get("payslip_id") or links.get("employee_id")
                 or links.get("engagement_id") or links.get("client_id"), module="email", actor=actor,
                 new={"to": to, "subject": log.subject, "status": log.status, "trigger": trigger},
                 refs={"email_id": log.id, "attachments": [n for n, _, _ in attachments]})
    return log


def send_plain(*, to: str, subject: str, body: str, template: str,
               attachments: list[tuple[str, bytes, str]] | None = None, cc: str | None = None) -> EmailLog | None:
    """System emails rendered from a .txt template (sign-in links, codes, application results).

    Sign-in links and codes are always sent (whatever the switches say) and their body is hidden in the history,
    so nobody can copy a working link out of the log."""
    to = (to or "").strip()
    if not to:
        return None
    kind, category, hide = TEMPLATE_KINDS.get(template, ("notification", None, False))
    log = EmailLog(kind=kind, trigger="auto", category=category, to_addr=to, cc=cc, subject=subject,
                   message="(Contains a one-time sign-in link or code — not stored.)" if hide else body,
                   attachments=[{"name": n, "size": len(d)} for n, d, _ in attachments or []])
    db.session.add(log)
    db.session.flush()
    if not is_enabled(category):
        return _skip(log, f"Not sent: automatic emails for “{CATEGORIES[category][0]}” are switched off.")
    _attempt(log, lambda acc: deliver(to, subject, body, attachments=attachments, cc=cc, account=acc))
    if log.status == "failed" and hide:
        # the caller shows the link on screen / asks to retry; surface the failure in the app log too
        current_app.logger.warning("sign-in email to %s failed: %s", to, log.error)
    return log


def history(*, client_id=None, engagement_id=None, employee_id=None, invoice_id=None, payslip_id=None,
            limit: int = 50) -> list[EmailLog]:
    conds = []
    for col, val in ((EmailLog.client_id, client_id), (EmailLog.engagement_id, engagement_id),
                     (EmailLog.employee_id, employee_id), (EmailLog.invoice_id, invoice_id),
                     (EmailLog.payslip_id, payslip_id)):
        if val is not None:
            conds.append(col == val)
    if not conds:
        return []
    return db.session.scalars(select(EmailLog).where(or_(*conds)).order_by(EmailLog.sent_at.desc()).limit(limit)).all()


def employee_email(emp: Employee) -> str | None:
    return emp.email


# ------------------------------------------------------------------ automatic: invoice on issue

def client_recipient(client) -> tuple[str | None, str | None]:
    """(email, name) to write to at a client: primary contact with an email, else the client's own email."""
    from app.models import ClientContact
    if client is None:
        return None, None
    contact = db.session.scalars(select(ClientContact).where(ClientContact.client_id == client.id,
                                                             ClientContact.email.is_not(None))
                                 .order_by(ClientContact.is_primary.desc())).first()
    if contact is not None:
        return contact.email, contact.name
    return client.email, None


def invoice_facts(inv: Invoice) -> list[tuple[str, str]]:
    from app.utils.money import format_inr
    out = [("Invoice number", inv.invoice_no or "—"), ("Invoice date", f"{inv.invoice_date:%d-%m-%Y}")]
    if inv.due_date:
        out.append(("Due date", f"{inv.due_date:%d-%m-%Y}"))
    out.append(("Amount payable", f"₹ {format_inr(inv.total_amount)}"))
    return out


def auto_send_invoice(inv: Invoice, actor) -> EmailLog | None:
    """Email an issued invoice to the client. None = no address on file (the caller opens Compose instead)."""
    from app.models import Client, Engagement
    client = db.session.get(Client, inv.client_id)
    to, name = client_recipient(client)
    to = inv.bill_to_email or to
    name = inv.bill_to_contact or name
    if not to:
        return None
    eng = db.session.get(Engagement, inv.engagement_id) if inv.engagement_id else None
    subject, message = preset("invoice", invoice=inv, name=name, extra={"about": eng.title if eng else None})
    return send(to=to, subject=subject, message=message, kind="invoice", trigger="auto", category="invoice",
                attachments=[invoice_attachment(inv)], facts=invoice_facts(inv), actor=actor,
                client_id=inv.client_id, engagement_id=inv.engagement_id, invoice_id=inv.id)
