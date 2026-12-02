"""Documents → Invoices. Admin-only."""
from __future__ import annotations

import uuid
from decimal import Decimal

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.blueprints.auth.forms import EmptyForm
from app.blueprints.engagements.forms import ReceiveForm, bank_choices, client_choices, tax_choices
from app.blueprints.invoices.forms import CancelForm, EmailInvoiceForm, ImportForm, InvoiceForm
from app.extensions import db
from app.models import (ActivityLog, Client, ClientContact, Engagement, File, Invoice, PaymentPhase, TaxRate, User,
                        WorkshopSection)
from app.security.decorators import require_admin
from app.services import invoices as svc
from app.services import receipts as rsvc
from app.services.storage import DOCUMENT_TYPES, StorageError, read_bytes, save_upload
from app.utils.dates import today_ist

bp = Blueprint("invoices", __name__, url_prefix="/invoices")
bp.before_request(require_admin)

ENG_EP = {"project": "projects", "workshop": "workshops", "program": "programs", "event": "events"}
SERIES_LABEL = {"INV_WORKSHOP": "Workshop", "INV_PROGRAM": "Program", "INV_PROJECT": "Project",
                "INV_EVENT": "Event", "INV_OTHER": "Other"}


def _inv_or_404(inv_id) -> Invoice:
    inv = db.session.get(Invoice, inv_id)
    if inv is None:
        abort(404)
    return inv


# ------------------------------------------------------------------ list / dashboard

@bp.get("/")
def index():
    f = {k: request.args.get(k) or "" for k in ("q", "status", "series", "from", "to")}
    where, params = ["1=1"], {}
    if f["status"] == "overdue":
        where.append("b.is_overdue")
    elif f["status"]:
        where.append("i.status = :st"); params["st"] = f["status"]
    if f["series"]:
        where.append("i.series_code = :se"); params["se"] = f["series"]
    if f["from"]:
        where.append("i.invoice_date >= CAST(:df AS date)"); params["df"] = f["from"]
    if f["to"]:
        where.append("i.invoice_date <= CAST(:dt AS date)"); params["dt"] = f["to"]
    if f["q"]:
        where.append("(i.invoice_no ILIKE :q OR i.bill_to_name ILIKE :q OR e.code ILIKE :q OR e.title ILIKE :q)")
        params["q"] = f"%{f['q']}%"
    from app.services import exports
    if (fmt := exports.wanted()):
        return _export_invoices(" AND ".join(where), params, fmt)
    rows = db.session.execute(text(f"""
        SELECT i.id, i.invoice_no, i.series_code, i.status, i.invoice_date, i.due_date, i.bill_to_name, i.source,
               i.total_amount, b.amount_received, b.balance_due, b.is_overdue, e.code AS eng_code, e.title AS eng_title
        FROM invoices i JOIN v_invoice_balance b ON b.id = i.id LEFT JOIN engagements e ON e.id = i.engagement_id
        WHERE {' AND '.join(where)}
        ORDER BY (i.status = 'draft') DESC, i.invoice_date DESC, i.invoice_no DESC NULLS FIRST LIMIT 300"""),
        params).mappings().all()
    stats = db.session.execute(text("""
        SELECT count(*) FILTER (WHERE status NOT IN ('draft','cancelled')) issued,
               count(*) FILTER (WHERE status = 'draft') drafts,
               coalesce(sum(total_amount) FILTER (WHERE status NOT IN ('draft','cancelled')),0) invoiced,
               coalesce(sum(amount_received) FILTER (WHERE status NOT IN ('draft','cancelled')),0) received,
               coalesce(sum(balance_due) FILTER (WHERE status IN ('issued','partially_paid')),0) outstanding,
               coalesce(sum(balance_due) FILTER (WHERE is_overdue),0) overdue,
               count(*) FILTER (WHERE is_overdue) overdue_count
        FROM v_invoice_balance""")).mappings().one()
    return render_template("invoices/index.html", rows=rows, stats=stats, f=f, series=SERIES_LABEL)


def _export_invoices(where: str, params: dict, fmt: str):
    """Every matching invoice with its GST split and payment position (GSTR-1 / income-tax ready)."""
    from app.services import exports
    from app.utils.india import STATE_CHOICES
    states = dict(STATE_CHOICES)
    rows = db.session.execute(text(f"""
        SELECT i.*, b.amount_received, b.balance_due, b.is_overdue, e.code AS eng_code, e.type AS eng_type,
               e.title AS eng_title, s.title AS section_title, ph.name AS phase_name, cl.name AS client_name,
               (SELECT string_agg(it.description || ' × ' || trim(to_char(it.quantity, 'FM999999990.###')), '; '
                                  ORDER BY it.seq) FROM invoice_items it WHERE it.invoice_id = i.id) AS items,
               (SELECT max(it.tax_rate) FROM invoice_items it WHERE it.invoice_id = i.id) AS gst_rate,
               ib.full_name AS issued_by_name
        FROM invoices i JOIN v_invoice_balance b ON b.id = i.id LEFT JOIN engagements e ON e.id = i.engagement_id
        LEFT JOIN workshop_sections s ON s.id = i.section_id LEFT JOIN payment_phases ph ON ph.id = i.payment_phase_id
        LEFT JOIN clients cl ON cl.id = i.client_id LEFT JOIN users ib ON ib.id = i.issued_by
        WHERE {where} ORDER BY i.invoice_date, i.invoice_no NULLS LAST"""), params).mappings().all()
    cols = [("Invoice no.", "text"), ("Invoice date", "date"), ("Due date", "date"), ("Status", "text"),
            ("Overdue", "text"), ("Series", "text"), ("Billed to", "text"), ("Client", "text"), ("Client GSTIN", "text"),
            ("Client state", "text"), ("Place of supply", "text"), ("Contact", "text"), ("Email", "text"),
            ("PO / reference", "text"), ("Linked to", "text"), ("Title", "text"), ("Covers", "text"),
            ("Items", "text"), ("Subtotal", "money"), ("Discount", "money"), ("Taxable value", "money"),
            ("GST %", "number"), ("CGST", "money"), ("SGST", "money"), ("IGST", "money"), ("Round off", "money"),
            ("Invoice total", "money"), ("Received", "money"), ("Balance due", "money"), ("Amount in words", "text"),
            ("Source", "text"), ("Issued by", "text"), ("Issued on", "datetime"), ("Cancel reason", "text"),
            ("Notes", "text")]
    out = [[r["invoice_no"] or "Draft", r["invoice_date"], r["due_date"], r["status"].replace("_", " ").capitalize(),
            "Yes" if r["is_overdue"] else "No", SERIES_LABEL.get(r["series_code"], r["series_code"]),
            r["bill_to_name"], r["client_name"], r["bill_to_gstin"], states.get(r["bill_to_state_code"] or ""),
            states.get(r["place_of_supply"] or ""), r["bill_to_contact"], r["bill_to_email"], r["reference_no"],
            f"{r['eng_type'].capitalize()} {r['eng_code']}" if r["eng_code"] else None, r["eng_title"],
            (f"Section · {r['section_title']}" if r["section_title"] else r["phase_name"] or
             ("Overall workshop" if r["layout"] == "workshop" else None)),
            r["items"], r["subtotal"], r["discount_amount"], r["taxable_amount"], r["gst_rate"], r["cgst_amount"],
            r["sgst_amount"], r["igst_amount"], r["round_off"], r["total_amount"],
            r["amount_received"] if r["status"] not in ("draft", "cancelled") else None,
            r["balance_due"] if r["status"] in ("issued", "partially_paid") else None, r["amount_in_words"],
            "Imported" if r["source"] == "imported" else "Portal", r["issued_by_name"], r["issued_at"],
            r["cancel_reason"], r["notes"]] for r in rows]
    return exports.respond("invoices", cols, out, fmt, actor=current_user, module="invoices")


# ------------------------------------------------------------------ create / edit draft

def _load_form(form: InvoiceForm) -> InvoiceForm:
    form.client_id.choices = client_choices()
    form.tax_rate_id.choices = tax_choices()
    form.bank_account_id.choices = bank_choices()
    return form


def _context_objects(inv: Invoice | None):
    """(engagement, phase, section) for a new draft (query args) or an existing one."""
    if inv is not None:
        eng = db.session.get(Engagement, inv.engagement_id) if inv.engagement_id else None
        phase = db.session.get(PaymentPhase, inv.payment_phase_id) if inv.payment_phase_id else None
        section = db.session.get(WorkshopSection, inv.section_id) if inv.section_id else None
        return eng, phase, section
    eng = phase = section = None
    try:
        if request.args.get("engagement_id"):
            eng = db.session.get(Engagement, uuid.UUID(request.args["engagement_id"]))
        if request.args.get("phase_id"):
            phase = db.session.get(PaymentPhase, uuid.UUID(request.args["phase_id"]))
        if request.args.get("section_id"):
            section = db.session.get(WorkshopSection, uuid.UUID(request.args["section_id"]))
    except ValueError:
        abort(400)
    if phase is not None and (eng is None or phase.engagement_id != eng.id):
        abort(400)
    if section is not None and (eng is None or section.engagement_id != eng.id):
        abort(400)
    return eng, phase, section


def _prefill(form: InvoiceForm, eng, phase, section=None):
    company = svc.company()
    form.invoice_date.data = today_ist()
    form.due_date.data = svc.due_date_default(form.invoice_date.data)
    form.terms.data = company.invoice_terms
    default_bank = svc.default_bank_id()
    if default_bank:
        form.bank_account_id.data = str(default_bank)
    exempt = db.session.scalar(select(TaxRate.id).where(TaxRate.is_exempt.is_(True), TaxRate.is_active.is_(True)))
    form.tax_rate_id.data = str(eng.tax_rate_id) if eng and eng.tax_rate_id else (str(exempt) if exempt else "")
    client_id = eng.client_id if eng else (request.args.get("client_id") or None)
    client = db.session.get(Client, uuid.UUID(str(client_id))) if client_id else None
    contact = db.session.get(ClientContact, eng.primary_contact_id) if eng and eng.primary_contact_id else None
    if client:
        form.client_id.data = str(client.id)
        for k, v in svc.bill_to_from_client(client, contact).items():
            getattr(form, k).data = v
    if phase is not None:
        form.layout.data = "instalment"
        form.domain.data = eng.category
        form.instalment_label.data = phase.name
    elif eng is not None and eng.type == "workshop":
        form.layout.data = "workshop"
        details, _ = svc.workshop_details(eng, section=section)
        form.fee_per_student.data = Decimal(details["fee_per_student"]) if details["fee_per_student"] else None
    else:
        form.layout.data = "itemized"
        if eng is not None:
            form.lines[0].form.description.data = eng.title
            form.lines[0].form.quantity.data = Decimal(1)
            form.lines[0].form.rate.data = eng.contract_value or None


def _draft_input(form: InvoiceForm, eng, phase, section=None) -> svc.DraftInput:
    header = {k: getattr(form, k).data for k in svc.HEADER_FIELDS}
    header["bank_account_id"] = uuid.UUID(form.bank_account_id.data) if form.bank_account_id.data else None
    layout = form.layout.data
    details = None
    if layout == "workshop":
        if eng is None or eng.type != "workshop":
            raise svc.InvoiceError("The workshop layout needs a workshop.")
        details, lines = svc.workshop_details(eng, form.fee_per_student.data, section=section)
    elif layout == "instalment":
        if phase is None:
            raise svc.InvoiceError("The instalment layout needs a payment phase. Create the invoice from the "
                                   "Payments tab of the project / program.")
        details, lines = svc.instalment_details(eng, phase, form.domain.data, form.instalment_label.data)
    else:
        lines = [{"description": ln.form.description.data, "hsn_sac": None,
                  "quantity": ln.form.quantity.data or 1, "rate": ln.form.rate.data}
                 for ln in form.lines if (ln.form.description.data or "").strip() and ln.form.rate.data is not None]
    return svc.DraftInput(header=header, layout=layout, lines=lines, details=details,
                          tax_rate_id=uuid.UUID(form.tax_rate_id.data) if form.tax_rate_id.data else None,
                          discount=form.discount.data or Decimal("0"))


@bp.route("/new", methods=["GET", "POST"])
@bp.route("/<uuid:inv_id>/edit", methods=["GET", "POST"])
def form(inv_id: uuid.UUID | None = None):
    inv = _inv_or_404(inv_id) if inv_id else None
    if inv is not None and inv.status != "draft":
        flash("Issued invoices can't be edited. Cancel it and create a new one if something is wrong.", "error")
        return redirect(url_for("invoices.detail", inv_id=inv.id))
    eng, phase, section = _context_objects(inv)
    form = _load_form(InvoiceForm(obj=inv))
    if request.method == "GET":
        if inv is None:
            _prefill(form, eng, phase, section)
        else:
            form.client_id.data = str(inv.client_id)
            form.bank_account_id.data = str(inv.bank_account_id or "")
            form.tax_rate_id.data = ""
            if inv.line_items and inv.line_items[0].tax_rate:
                tr = db.session.scalar(select(TaxRate.id).where(TaxRate.rate == inv.line_items[0].tax_rate))
                form.tax_rate_id.data = str(tr or "")
            else:
                exempt = db.session.scalar(select(TaxRate.id).where(TaxRate.is_exempt.is_(True)))
                form.tax_rate_id.data = str(exempt or "")
            form.discount.data = inv.discount_amount
            d = inv.details or {}
            form.fee_per_student.data = Decimal(d["fee_per_student"]) if d.get("fee_per_student") else None
            form.domain.data, form.instalment_label.data = d.get("domain"), d.get("instalment_label")
            for i, it in enumerate(inv.line_items[:len(form.lines)]):
                form.lines[i].form.description.data = it.description
                form.lines[i].form.quantity.data = it.quantity
                form.lines[i].form.rate.data = it.rate
    if form.validate_on_submit():
        try:
            client_id = uuid.UUID(form.client_id.data) if form.client_id.data else (eng.client_id if eng else None)
            if section is not None and form.layout.data != "workshop":
                raise svc.InvoiceError("Section-wise invoices use the workshop layout.")
            saved = svc.save_draft(inv, engagement=eng, phase=phase, client_id=client_id,
                                   data=_draft_input(form, eng, phase, section), actor=current_user, section=section)
        except svc.InvoiceError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Draft saved. Check the preview, then issue it to assign the number.", "success")
            return redirect(url_for("invoices.detail", inv_id=saved.id))
    others = []
    if eng is not None and eng.type == "workshop":
        others = db.session.execute(text("""
            SELECT i.id, i.invoice_no, i.status, i.total_amount, s.title AS section_title FROM invoices i
            LEFT JOIN workshop_sections s ON s.id = i.section_id
            WHERE i.engagement_id = :e AND i.status <> 'cancelled' AND (CAST(:me AS uuid) IS NULL OR i.id <> :me)"""),
            {"e": eng.id, "me": inv.id if inv else None}).mappings().all()
    return render_template("invoices/form.html", form=form, inv=inv, eng=eng, phase=phase, section=section,
                           others=others, eng_ep=ENG_EP)


# ------------------------------------------------------------------ detail & actions

@bp.get("/<uuid:inv_id>")
def detail(inv_id: uuid.UUID):
    inv = _inv_or_404(inv_id)
    eng = db.session.get(Engagement, inv.engagement_id) if inv.engagement_id else None
    phase = db.session.get(PaymentPhase, inv.payment_phase_id) if inv.payment_phase_id else None
    section = db.session.get(WorkshopSection, inv.section_id) if inv.section_id else None
    bal = db.session.execute(text("SELECT * FROM v_invoice_balance WHERE id = :i"), {"i": inv.id}).mappings().one()
    receipts = db.session.execute(text("""
        SELECT r.receipt_no, r.received_date, a.amount, r.payment_method, r.reference_no, r.status, t.txn_no
        FROM receipt_allocations a JOIN receipts r ON r.id = a.receipt_id
        LEFT JOIN transactions t ON t.source_type = 'receipt' AND t.source_id = r.id
        WHERE a.invoice_id = :i ORDER BY r.received_date"""), {"i": inv.id}).mappings().all()
    history = db.session.scalars(select(ActivityLog).where(ActivityLog.entity_type == "invoice",
                                                           ActivityLog.entity_id == inv.id)
                                 .order_by(ActivityLog.occurred_at.desc())).all()
    ef = EmailInvoiceForm()
    ef.to.data = inv.bill_to_email
    ef.subject.data = f"Invoice {inv.invoice_no} from {svc.company().legal_name}" if inv.invoice_no else ""
    ef.message.data = "Please find attached our invoice. Kindly arrange the payment by the due date."
    from app.services import outbox
    mails = outbox.history(invoice_id=inv.id)
    return render_template("invoices/detail.html", inv=inv, eng=eng, phase=phase, bal=bal, receipts=receipts, mails=mails,
                           history=history, empty=EmptyForm(), cancel_form=CancelForm(), email_form=ef,
                           eng_ep=ENG_EP, series=SERIES_LABEL, section=section)


@bp.get("/<uuid:inv_id>/pdf")
def pdf(inv_id: uuid.UUID):
    from app.services.invoice_pdf import render_pdf
    inv = _inv_or_404(inv_id)
    if inv.pdf_file_id and inv.status != "draft":
        data = read_bytes(db.session.get(File, inv.pdf_file_id))
    else:
        data = render_pdf(inv)
    name = f"{inv.invoice_no or 'DRAFT'}.pdf"
    resp = Response(data, mimetype="application/pdf")
    disposition = "attachment" if request.args.get("download") else "inline"
    resp.headers["Content-Disposition"] = f'{disposition}; filename="{name}"'
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@bp.post("/<uuid:inv_id>/issue")
def issue(inv_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    inv = _inv_or_404(inv_id)
    try:
        issued = svc.issue(inv, current_user)
    except svc.InvoiceError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        db.session.commit()
        from app.services import outbox
        log = outbox.auto_send_invoice(issued, current_user) if outbox.is_enabled("invoice") else None
        db.session.commit()
        if log is not None and log.status == "sent":
            flash(f"Issued as {issued.invoice_no} and emailed to {log.to_addr}.", "success")
            return redirect(url_for("invoices.detail", inv_id=inv.id))
        if log is not None:
            flash(f"Issued as {issued.invoice_no}, but the email failed: {log.error}. Try again below.", "error")
        else:
            flash(f"Issued as {issued.invoice_no}. Now email it to the client — or skip and send it later.", "success")
        return redirect(url_for("mail.compose", invoice_id=inv.id))
    return redirect(url_for("invoices.detail", inv_id=inv.id))


@bp.post("/<uuid:inv_id>/delete")
def delete(inv_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    inv = _inv_or_404(inv_id)
    try:
        svc.delete_draft(inv, current_user)
    except svc.InvoiceError as exc:
        db.session.rollback()
        flash(str(exc), "error")
        return redirect(url_for("invoices.detail", inv_id=inv.id))
    db.session.commit()
    flash("Draft deleted.", "success")
    return redirect(url_for("invoices.index"))


@bp.post("/<uuid:inv_id>/cancel")
def cancel(inv_id: uuid.UUID):
    inv = _inv_or_404(inv_id)
    form = CancelForm()
    if not form.validate_on_submit():
        flash("A reason is required to cancel an invoice.", "error")
        return redirect(url_for("invoices.detail", inv_id=inv.id))
    try:
        svc.cancel(inv, form.reason.data, current_user)
    except svc.InvoiceError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        db.session.commit()
        flash(f"{inv.invoice_no} cancelled. The number stays used and the invoice remains on record.", "success")
    return redirect(url_for("invoices.detail", inv_id=inv.id))


@bp.route("/<uuid:inv_id>/receive", methods=["GET", "POST"])
def receive(inv_id: uuid.UUID):
    inv = _inv_or_404(inv_id)
    if inv.payment_phase_id:
        eng = db.session.get(Engagement, inv.engagement_id)
        return redirect(url_for(f"{ENG_EP[eng.type]}.receive", eng_id=eng.id, phase_id=inv.payment_phase_id))
    balance = inv.total_amount - svc.received_on(inv.id)
    form = ReceiveForm(prefix="r").load_choices()
    duplicate_of = None
    if request.method == "GET":
        form.amount.data = balance if balance > 0 else None
        form.received_date.data = today_ist()
        form.idempotency_key.data = uuid.uuid4().hex
        if inv.bank_account_id:
            form.bank_account_id.data = str(inv.bank_account_id)
    if form.validate_on_submit():
        try:
            proof_id = None
            if form.proof.data and getattr(form.proof.data, "filename", ""):
                proof_id = save_upload(form.proof.data, allowed=DOCUMENT_TYPES, folder="payment-proofs",
                                       sensitivity="confidential", actor=current_user).id
            receipt, created = rsvc.record_invoice_receipt(
                inv.id, amount=form.amount.data, received_date=form.received_date.data,
                bank_account_id=uuid.UUID(form.bank_account_id.data), payment_method=form.payment_method.data,
                reference_no=form.reference_no.data, description=form.description.data,
                idempotency_key=form.idempotency_key.data, proof_file_id=proof_id, actor=current_user,
                confirm_duplicate_reference=form.confirm_duplicate_reference.data)
        except rsvc.DuplicateReference as exc:
            db.session.rollback()
            duplicate_of = exc.existing
        except (rsvc.ReceiptError, StorageError) as exc:
            db.session.rollback()
            flash(str(exc), "error")
        except IntegrityError:
            db.session.rollback()
            flash("This payment was already recorded.", "info")
            return redirect(url_for("invoices.detail", inv_id=inv.id))
        else:
            db.session.commit()
            flash(f"Recorded ₹{receipt.amount:,.2f} as {receipt.receipt_no}." if created
                  else f"Already recorded as {receipt.receipt_no}.", "success" if created else "info")
            return redirect(url_for("invoices.detail", inv_id=inv.id))
    return render_template("invoices/receive.html", form=form, inv=inv, balance=balance, duplicate_of=duplicate_of)


@bp.post("/<uuid:inv_id>/email")
def email(inv_id: uuid.UUID):
    from app.services import audit
    from app.services.mailer import send_email
    inv = _inv_or_404(inv_id)
    form = EmailInvoiceForm()
    if inv.status in ("draft", "cancelled"):
        flash("Only issued invoices can be emailed.", "error")
    elif not form.validate_on_submit():
        flash("Enter a valid recipient email, subject and message.", "error")
    else:
        from app.services import outbox
        log = outbox.send(to=form.to.data, cc=form.cc.data, subject=form.subject.data, message=form.message.data,
                          kind="invoice", attachments=[outbox.invoice_attachment(inv)], actor=current_user,
                          invoice_id=inv.id, client_id=inv.client_id, engagement_id=inv.engagement_id)
        db.session.commit()
        flash(f"{inv.invoice_no} emailed to {form.to.data}." if log.status == "sent"
              else f"Email failed: {log.error}", "success" if log.status == "sent" else "error")
    return redirect(url_for("invoices.detail", inv_id=inv.id))


# ------------------------------------------------------------------ legacy import

@bp.route("/import", methods=["GET", "POST"])
def import_legacy():
    from app.services import invoice_import as imp
    form = ImportForm()
    rows, error = None, None
    if form.validate_on_submit():
        upload = form.file.data
        if not upload or not getattr(upload, "filename", ""):
            error = "Choose a CSV file."
        else:
            try:
                rows = imp.parse(upload.read(2 * 1024 * 1024))
            except ValueError as exc:
                error = str(exc)
            else:
                if form.confirm.data and not any(r.errors for r in rows):
                    try:
                        n = imp.run_import(rows, current_user)
                    except (ValueError, IntegrityError) as exc:
                        db.session.rollback()
                        error = f"Nothing was imported: {exc}"
                    else:
                        db.session.commit()
                        flash(f"Imported {n} invoice(s). Numbering now continues after the imported numbers.", "success")
                        return redirect(url_for("invoices.index"))
                db.session.rollback()
    return render_template("invoices/import.html", form=form, rows=rows, error=error)
