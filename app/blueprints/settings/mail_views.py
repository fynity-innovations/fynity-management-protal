"""Settings → Mail accounts (Brevo SMTP senders) and Automatic emails (on / off per category)."""
from __future__ import annotations

import uuid

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from flask_wtf import FlaskForm
from wtforms import BooleanField, EmailField, IntegerField, PasswordField, StringField
from wtforms.validators import DataRequired, Email, Length, NumberRange, Optional

from app.blueprints.auth.forms import EmptyForm
from app.blueprints.settings import bp
from app.extensions import db
from app.models import MailAccount
from app.services import outbox


class MailAccountForm(FlaskForm):
    label = StringField("Name for this account", validators=[Optional(), Length(max=80)],
                        description="Shown when you choose which account to send from, e.g. “Main” or “Certificates”.")
    from_name = StringField("Sender name", default="Fynity Innovations", validators=[DataRequired(), Length(max=80)])
    from_email = EmailField("Sender email", validators=[DataRequired(), Email(), Length(max=254)],
                            description="Must be a verified sender in Brevo (Brevo → Senders, domains & IPs).")
    smtp_username = StringField("SMTP login", validators=[DataRequired(), Length(max=254)],
                                description="Brevo → SMTP & API → SMTP tab, e.g. 8a1b2c001@smtp-brevo.com")
    smtp_password = PasswordField("SMTP key", validators=[Optional(), Length(max=300)])
    smtp_host = StringField("SMTP server", default="smtp-relay.brevo.com", validators=[Optional(), Length(max=120)])
    smtp_port = IntegerField("Port", default=587, validators=[Optional(), NumberRange(1, 65535)])
    daily_limit = IntegerField("Daily limit", default=300, validators=[DataRequired(), NumberRange(1, 100000)],
                               description="The portal stops using this account for the day once it has sent this many.")
    is_default = BooleanField("Default account", description="Used first for automatic emails.")
    is_active = BooleanField("Active", default=True)


@bp.get("/mail-accounts")
def mail_accounts():
    return render_template("settings/mail_accounts.html", usage=outbox.account_usage(),
                           inactive=[a for a in outbox.accounts(active_only=False) if not a.is_active],
                           backend=_backend(), empty=EmptyForm(), tab="mail")


def _backend() -> str:
    from flask import current_app
    return current_app.config.get("MAIL_BACKEND", "console")


@bp.route("/mail-accounts/new", methods=["GET", "POST"])
@bp.route("/mail-accounts/<uuid:acc_id>", methods=["GET", "POST"])
def mail_account_form(acc_id: uuid.UUID | None = None):
    acc = db.session.get(MailAccount, acc_id) if acc_id else None
    if acc_id and acc is None:
        abort(404)
    form = MailAccountForm(obj=acc)
    if request.method == "GET":
        form.smtp_password.data = ""
    if form.validate_on_submit():
        try:
            outbox.save_account(acc, form.data, current_user)
        except outbox.OutboxError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Mail account saved. Use “Test” to check the login.", "success")
            return redirect(url_for("settings.mail_accounts"))
    return render_template("settings/mail_account_form.html", form=form, acc=acc, tab="mail")


@bp.post("/mail-accounts/<uuid:acc_id>/test")
def mail_account_test(acc_id: uuid.UUID):
    from app.services.mailer import test_connection
    acc = db.session.get(MailAccount, acc_id) or abort(404)
    if not EmptyForm().validate_on_submit():
        abort(400)
    to = (request.form.get("to") or current_user.email or "").strip()
    try:
        test_connection(acc)
    except Exception as exc:                                   # noqa: BLE001 — show the server's reason
        flash(f"{acc.from_email}: login failed — {outbox._friendly(exc)}", "error")
        return redirect(url_for("settings.mail_accounts"))
    log = outbox.send(to=to, subject="Test email from the Fynity Portal",
                      message="Hello,\n\nThis is a test email to check that this mail account works. "
                              "No action is needed.", kind="custom", actor=current_user, account_id=acc.id)
    db.session.commit()
    if log.status == "sent":
        flash(f"Login OK — test email sent from {acc.from_email} to {to}.", "success")
    else:
        flash(f"Test email failed: {log.error}", "error")
    return redirect(url_for("settings.mail_accounts"))


@bp.route("/automatic-emails", methods=["GET", "POST"])
def mail_rules():
    form = EmptyForm()
    if form.validate_on_submit():
        outbox.set_rules({c for c in outbox.CATEGORIES if request.form.get(f"rule-{c}") == "on"}, current_user)
        db.session.commit()
        flash("Automatic email settings saved.", "success")
        return redirect(url_for("settings.mail_rules"))
    return render_template("settings/mail_rules.html", rules=outbox.rules(), form=form, tab="auto_mail")
