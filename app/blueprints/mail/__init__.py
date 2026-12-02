"""Compose and send branded emails (admins): invoices, payslips, welcome / agreement mails, any message."""
from __future__ import annotations

import uuid

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from flask_wtf import FlaskForm
from flask_wtf.file import MultipleFileField
from wtforms import BooleanField, HiddenField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional

from app.extensions import db
from app.models import Client, ClientContact, Employee, Engagement, FeedbackForm, Invoice, Payslip
from app.security import safe_next
from app.security.decorators import require_admin
from app.services import outbox
from app.services.storage import DOCUMENT_TYPES, sniff_mime
from app.utils.params import absolute_url

bp = Blueprint("mail", __name__, url_prefix="/mail")
bp.before_request(require_admin)

ENG_EP = {"project": "projects", "workshop": "workshops", "program": "programs", "event": "events"}
EMPLOYEE_KINDS = [("welcome", "Welcome & congratulations"), ("agreement", "Agreement"), ("custom", "Other message")]


class ComposeForm(FlaskForm):
    kind = SelectField("Type of email", choices=[(k, v) for k, v in outbox.KIND_LABELS.items()], default="custom")
    to = StringField("To", validators=[DataRequired(), Length(max=254)])
    cc = StringField("Cc", validators=[Optional(), Length(max=500)], description="Separate several addresses with commas.")
    subject = StringField("Subject", validators=[DataRequired(), Length(max=200)])
    message = TextAreaField("Message", validators=[DataRequired(), Length(max=8000)],
                            description="Leave a blank line between paragraphs.")
    attach_main = BooleanField("Attach the document", default=True)
    files = MultipleFileField("Add more attachments (PDF or images)")
    request_ack = BooleanField("Ask the recipient to acknowledge receipt")
    next = HiddenField()


def _uuid(name):
    v = request.values.get(name)
    try:
        return uuid.UUID(v) if v else None
    except ValueError:
        abort(404)


def _context():
    """What the email is about, from the query string / form."""
    ctx = {"invoice": None, "payslip": None, "employee": None, "client": None, "engagement": None, "feedback": None}
    if (fid := _uuid("feedback_id")):
        ctx["feedback"] = db.session.get(FeedbackForm, fid) or abort(404)
    if (iid := _uuid("invoice_id")):
        ctx["invoice"] = db.session.get(Invoice, iid) or abort(404)
        ctx["client"] = db.session.get(Client, ctx["invoice"].client_id)
        if ctx["invoice"].engagement_id:
            ctx["engagement"] = db.session.get(Engagement, ctx["invoice"].engagement_id)
    if (pid := _uuid("payslip_id")):
        ctx["payslip"] = db.session.get(Payslip, pid) or abort(404)
        ctx["employee"] = db.session.get(Employee, ctx["payslip"].employee_id)
    if (eid := _uuid("employee_id")):
        ctx["employee"] = db.session.get(Employee, eid) or abort(404)
    if (cid := _uuid("client_id")):
        ctx["client"] = db.session.get(Client, cid) or abort(404)
    if (gid := _uuid("engagement_id")):
        ctx["engagement"] = db.session.get(Engagement, gid) or abort(404)
        if ctx["client"] is None and ctx["engagement"].client_id:
            ctx["client"] = db.session.get(Client, ctx["engagement"].client_id)
    return ctx


def _client_recipient(client: Client | None) -> tuple[str | None, str | None]:
    if client is None:
        return None, None
    from sqlalchemy import select
    contact = db.session.scalars(select(ClientContact).where(ClientContact.client_id == client.id,
                                                             ClientContact.email.is_not(None))
                                 .order_by(ClientContact.is_primary.desc())).first()
    if contact is not None:
        return contact.email, contact.name
    return client.email, None


def _back_url(ctx) -> str:
    if ctx["feedback"]:
        return url_for("feedback.results", form_id=ctx["feedback"].id)
    if ctx["invoice"]:
        return url_for("invoices.detail", inv_id=ctx["invoice"].id)
    if ctx["payslip"]:
        return url_for("payroll.payslip", ps_id=ctx["payslip"].id)
    if ctx["employee"]:
        return url_for("employees.profile", emp_id=ctx["employee"].id, tab="emails")
    if ctx["engagement"]:
        return url_for(f"{ENG_EP[ctx['engagement'].type]}.detail", eng_id=ctx["engagement"].id, tab="history")
    if ctx["client"]:
        return url_for("clients.detail", client_id=ctx["client"].id)
    return url_for("mail.index")


def _main_attachment(kind, ctx):
    """(label, loader) for the document that naturally goes with this email, or None."""
    if ctx["invoice"]:
        return f"Invoice {ctx['invoice'].invoice_no or '(draft)'} (PDF)", lambda: outbox.invoice_attachment(ctx["invoice"])
    if ctx["payslip"]:
        return f"Payslip {ctx['payslip'].payslip_no or '(draft)'} (PDF)", lambda: outbox.payslip_attachment(ctx["payslip"])
    if kind == "agreement" and ctx["employee"]:
        from app.services import agreements
        ag = agreements.get("employee", ctx["employee"].id)
        if ag and ag.file_id:
            return "Signed agreement copy", lambda: outbox.file_attachment(ag.file_id)
    return None


def _facts(kind, ctx) -> list[tuple[str, str]]:
    inv, ps, emp = ctx["invoice"], ctx["payslip"], ctx["employee"]
    if inv is not None and kind == "invoice":
        out = [("Invoice number", inv.invoice_no or "—"), ("Invoice date", f"{inv.invoice_date:%d-%m-%Y}")]
        if inv.due_date:
            out.append(("Due date", f"{inv.due_date:%d-%m-%Y}"))
        from app.utils.money import format_inr
        out.append(("Amount payable", f"₹ {format_inr(inv.total_amount)}"))
        return out
    if ps is not None and kind == "payslip":
        return [("Pay period", f"{ps.period_start:%B %Y}"), ("Payslip number", ps.payslip_no or "—")]
    if emp is not None and kind in ("welcome", "agreement"):
        out = [("Employee ID", emp.employee_code or "—")]
        if emp.designation:
            out.append(("Role", emp.designation))
        if emp.joining_date:
            out.append(("Start date", f"{emp.joining_date:%d-%m-%Y}"))
        return out
    return []


@bp.route("/compose", methods=["GET", "POST"])
def compose():
    ctx = _context()
    form = ComposeForm()
    default_kind = ("invoice" if ctx["invoice"] else "payslip" if ctx["payslip"] else
                    "feedback" if ctx["feedback"] else
                    request.values.get("kind") or ("welcome" if ctx["employee"] else "custom"))
    if default_kind not in outbox.KIND_LABELS:
        default_kind = "custom"
    kind = form.kind.data if request.method == "POST" and form.kind.data in outbox.KIND_LABELS else default_kind
    main = _main_attachment(kind, ctx)
    back = safe_next(request.values.get("next")) or _back_url(ctx)

    if request.method == "GET":
        form.kind.data = kind
        form.next.data = back
        if ctx["feedback"] is not None and ctx["employee"] is None:
            to, name = (_client_recipient(ctx["client"]) if ctx["feedback"].audience == "clients" else (None, None))
        elif ctx["employee"] is not None:
            to, name = ctx["employee"].email, ctx["employee"].full_name
        else:
            to, name = _client_recipient(ctx["client"])
            if ctx["invoice"] is not None:
                to = ctx["invoice"].bill_to_email or to
                name = ctx["invoice"].bill_to_contact or name
        if not to and ctx["client"] is not None:            # fall back to whoever we emailed last time
            from sqlalchemy import select as _select
            from app.models import EmailLog
            to = db.session.scalar(_select(EmailLog.to_addr).where(EmailLog.client_id == ctx["client"].id,
                                                                   EmailLog.status == "sent")
                                   .order_by(EmailLog.sent_at.desc()).limit(1))
        form.to.data = to
        about = ctx["engagement"].title if ctx["engagement"] else None
        form.subject.data, form.message.data = outbox.preset(kind, invoice=ctx["invoice"], payslip=ctx["payslip"],
                                                             employee=ctx["employee"], name=name,
                                                             extra={"about": about, "title": ctx["feedback"].title
                                                                    if ctx["feedback"] else None})
        form.request_ack.data = kind in ("welcome", "agreement")

    if form.validate_on_submit():
        try:
            attachments = []
            if main and form.attach_main.data:
                a = main[1]()
                if a:
                    attachments.append(a)
            for f in form.files.data or []:
                if not getattr(f, "filename", ""):
                    continue
                data = f.read(outbox.MAX_ATTACH + 1)
                mime = sniff_mime(data)
                if mime not in DOCUMENT_TYPES:
                    raise outbox.OutboxError(f"{f.filename}: only PDF and image files can be attached.")
                attachments.append((f.filename, data, mime))
            button = None
            if ctx["feedback"] is not None:
                button = ("Give your feedback", absolute_url("public.feedback_form", token=ctx["feedback"].token))
            elif kind == "welcome":
                button = ("Open the Fynity Portal", absolute_url("auth.login"))
            log = outbox.send(to=form.to.data, cc=form.cc.data, subject=form.subject.data, message=form.message.data,
                              kind=kind, attachments=attachments, request_ack=form.request_ack.data,
                              facts=_facts(kind, ctx), button=button, actor=current_user,
                              client_id=getattr(ctx["client"], "id", None),
                              engagement_id=getattr(ctx["engagement"], "id", None),
                              employee_id=getattr(ctx["employee"], "id", None),
                              invoice_id=getattr(ctx["invoice"], "id", None),
                              payslip_id=getattr(ctx["payslip"], "id", None))
        except outbox.OutboxError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            if log.status == "sent":
                flash(f"Email sent to {log.to_addr}.", "success")
            else:
                flash(f"The email could not be sent: {log.error}. It's saved in the history; try again later.", "error")
            return redirect(safe_next(form.next.data) or back)
    elif request.method == "POST":
        flash("Fill in the recipient, subject and message.", "error")

    return render_template("mail/compose.html", form=form, ctx=ctx, kind=kind, main=main, back=back,
                           employee_kinds=EMPLOYEE_KINDS, history=outbox.history(
                               client_id=None if ctx["employee"] else getattr(ctx["client"], "id", None),
                               employee_id=getattr(ctx["employee"], "id", None), limit=5))


# ------------------------------------------------------------------ history (Mail tab)

PAGE = 100


@bp.get("/")
def index():
    """Every email the portal sent, tried to send, or skipped — by day, with filters and search."""
    from datetime import datetime, timedelta

    from sqlalchemy import func, or_, select

    from app.models import EmailLog, MailAccount, User
    from app.utils.dates import IST, today_ist
    from app.utils.params import as_date, as_uuid

    a = request.args
    all_dates = a.get("date") == "all"
    day = as_date(a.get("date")) or today_ist()
    status = a.get("status") if a.get("status") in ("sent", "failed", "skipped") else None
    trigger = a.get("trigger") if a.get("trigger") in ("manual", "auto") else None
    kind = a.get("kind") if a.get("kind") in outbox.ALL_KIND_LABELS else None
    account = as_uuid(a.get("account"))
    q = (a.get("q") or "").strip()[:100]
    try:
        page = max(int(a.get("page") or 1), 1)
    except ValueError:
        page = 1

    conds = []
    if not all_dates:
        lo = datetime.combine(day, datetime.min.time(), IST)
        conds += [EmailLog.sent_at >= lo, EmailLog.sent_at < lo + timedelta(days=1)]
    if trigger:
        conds.append(EmailLog.trigger == trigger)
    if kind:
        conds.append(EmailLog.kind == kind)
    if account:
        conds.append(EmailLog.account_id == account)
    if q:
        like = f"%{q}%"
        conds.append(or_(EmailLog.to_addr.ilike(like), EmailLog.subject.ilike(like), EmailLog.cc.ilike(like),
                         EmailLog.message.ilike(like)))
    # counts ignore the status filter so the cards always show the full picture for the day
    counts = dict(db.session.execute(select(EmailLog.status, func.count()).where(*conds)
                                     .group_by(EmailLog.status)).all())
    if status:
        conds.append(EmailLog.status == status)
    total = db.session.scalar(select(func.count()).select_from(EmailLog).where(*conds)) or 0
    rows = db.session.scalars(select(EmailLog).where(*conds).order_by(EmailLog.sent_at.desc())
                              .limit(PAGE).offset((page - 1) * PAGE)).all()
    accounts = {acc.id: acc for acc in db.session.scalars(select(MailAccount)).all()}
    senders = dict(db.session.execute(select(User.id, User.full_name)
                                      .where(User.id.in_({r.sent_by for r in rows if r.sent_by}))).all()) if rows else {}
    return render_template("mail/index.html", rows=rows, total=total, page=page, pages=max((total - 1) // PAGE + 1, 1),
                           counts=counts, day=day, all_dates=all_dates, today=today_ist(),
                           prev_day=day - timedelta(days=1), next_day=day + timedelta(days=1),
                           f={"status": status, "trigger": trigger, "kind": kind, "account": account, "q": q},
                           kinds=outbox.ALL_KIND_LABELS, categories=outbox.CATEGORIES, accounts=accounts,
                           usage=outbox.account_usage(), senders=senders)
