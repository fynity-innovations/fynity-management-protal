"""Clients (colleges, companies, government), their contacts and interactions, and vendors. Admin-only."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import func, or_, select

from app.blueprints.auth.forms import EmptyForm
from app.blueprints.clients.forms import ContactForm, ClientForm, InteractionForm, ORG_TYPES, VendorForm
from app.extensions import db
from app.models import ActivityLog, Client, ClientContact, ClientInteraction, User, Vendor
from app.security.decorators import require_admin
from app.services import clients as svc

bp = Blueprint("clients", __name__)
bp.before_request(require_admin)

ORG_LABELS = dict(ORG_TYPES)


def _client_or_404(client_id: uuid.UUID) -> Client:
    c = db.session.get(Client, client_id)
    if c is None or c.deleted_at is not None:
        abort(404)
    return c


# ------------------------------------------------------------------ list

@bp.get("/clients")
def index():
    q = (request.args.get("q") or "").strip()
    org_type = request.args.get("type") or ""
    show = request.args.get("show") or "active"

    stmt = select(Client).where(Client.deleted_at.is_(None))
    if show == "active":
        stmt = stmt.where(Client.is_active.is_(True))
    elif show == "archived":
        stmt = stmt.where(Client.is_active.is_(False))
    if org_type:
        stmt = stmt.where(Client.org_type == org_type)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Client.name.ilike(like), Client.client_code.ilike(like), Client.city.ilike(like),
                              Client.email.ilike(like), Client.phone.ilike(like), Client.gstin.ilike(like)))
    page = db.paginate(stmt.order_by(Client.name), per_page=25, error_out=False)

    month_start = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    base = select(func.count()).select_from(Client).where(Client.deleted_at.is_(None))
    stats = {
        "total": db.session.scalar(base),
        "active": db.session.scalar(base.where(Client.is_active.is_(True))),
        "colleges": db.session.scalar(base.where(Client.org_type.in_(("college", "university")))),
        "new_this_month": db.session.scalar(base.where(Client.created_at >= month_start)),
    }
    primary = {}
    if page.items:
        for c in db.session.scalars(select(ClientContact).where(
                ClientContact.client_id.in_([x.id for x in page.items]), ClientContact.is_primary.is_(True),
                ClientContact.deleted_at.is_(None))):
            primary[c.client_id] = c
    return render_template("clients/index.html", page=page, stats=stats, primary=primary, org_types=ORG_TYPES,
                           org_labels=ORG_LABELS, f={"q": q, "type": org_type, "show": show})


# ------------------------------------------------------------------ create / edit

@bp.route("/clients/new", methods=["GET", "POST"])
@bp.route("/clients/<uuid:client_id>/edit", methods=["GET", "POST"])
def form(client_id: uuid.UUID | None = None):
    client = _client_or_404(client_id) if client_id else None
    form = ClientForm(obj=client)
    dupes = []
    if form.validate_on_submit():
        try:
            saved = svc.save_client(client, form.data, current_user, form.confirm_not_duplicate.data)
        except svc.PossibleDuplicate as exc:
            db.session.rollback()
            dupes = exc.dupes
        except svc.ClientError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash(f"Saved {saved.name} ({saved.client_code}).", "success")
            return redirect(url_for("clients.detail", client_id=saved.id))
    return render_template("clients/form.html", form=form, client=client, dupes=dupes)


@bp.post("/clients/<uuid:client_id>/archive")
def archive(client_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    client = _client_or_404(client_id)
    svc.set_client_active(client, not client.is_active, current_user)
    db.session.commit()
    flash(f"{client.name} {'restored' if client.is_active else 'archived'}.", "success")
    return redirect(url_for("clients.detail", client_id=client.id))


# ------------------------------------------------------------------ detail

@bp.get("/clients/<uuid:client_id>")
def detail(client_id: uuid.UUID):
    client = _client_or_404(client_id)
    contacts = db.session.scalars(select(ClientContact).where(
        ClientContact.client_id == client.id, ClientContact.deleted_at.is_(None))
        .order_by(ClientContact.is_primary.desc(), ClientContact.name)).all()
    interactions = db.session.scalars(select(ClientInteraction).where(ClientInteraction.client_id == client.id)
                                      .order_by(ClientInteraction.occurred_at.desc()).limit(20)).all()
    history = db.session.scalars(select(ActivityLog).where(ActivityLog.entity_type == "client",
                                                           ActivityLog.entity_id == client.id)
                                 .order_by(ActivityLog.occurred_at.desc()).limit(20)).all()
    names = dict(db.session.execute(select(User.id, User.full_name)).all())
    from sqlalchemy import text
    engagements = db.session.execute(text("""
        SELECT e.id, e.type, e.code, e.title, e.status, e.start_date, f.contract_value, f.cash_received, f.pending
        FROM engagements e JOIN v_engagement_financials f ON f.engagement_id = e.id
        WHERE e.client_id = :c AND e.deleted_at IS NULL ORDER BY e.start_date DESC NULLS LAST"""),
        {"c": client.id}).mappings().all()
    it_form = _interaction_form(contacts, engagements)
    invoices = db.session.execute(text("""
        SELECT i.id, i.invoice_no, i.status, i.invoice_date, i.total_amount, b.amount_received, b.balance_due,
               b.is_overdue, e.code AS eng_code, s.title AS section_title
        FROM invoices i JOIN v_invoice_balance b ON b.id = i.id LEFT JOIN engagements e ON e.id = i.engagement_id
        LEFT JOIN workshop_sections s ON s.id = i.section_id
        WHERE i.client_id = :c ORDER BY i.invoice_date DESC LIMIT 50"""), {"c": client.id}).mappings().all()
    from datetime import datetime as _dt, timezone as _tz
    from app.blueprints.calendar import meetings_for
    eng_codes = {e.id: e.code for e in engagements}
    from app.services import outbox
    return render_template("clients/detail.html", client=client, contacts=contacts, interactions=interactions,
                           mails=outbox.history(client_id=client.id),
                           invoices=invoices, meetings=meetings_for(client_id=client.id), eng_codes=eng_codes,
                           eng_options=[(str(e.id), f"{e.code} · {e.title[:40]}") for e in engagements],
                           now=_dt.now(_tz.utc),
                           engagements=engagements, types={"project": "projects", "workshop": "workshops",
                                                           "program": "programs", "event": "events"},
                           history=history, it_form=it_form, empty=EmptyForm(), org_labels=ORG_LABELS,
                           contact_names={c.id: c.name for c in contacts}, user_names=names)


def _interaction_form(contacts, engagements=()):
    f = InteractionForm(prefix="it")
    f.contact_id.choices = [("", "—")] + [(str(c.id), c.name) for c in contacts]
    f.engagement_id.choices = [("", "— General —")] + [(str(e["id"]), f"{e['code']} · {e['title'][:40]}")
                                                       for e in engagements]
    if not f.occurred_at.data:
        f.occurred_at.data = datetime.now(ZoneInfo(current_app.config["TIMEZONE"])).replace(second=0, microsecond=0,
                                                                                            tzinfo=None)
    return f


@bp.post("/clients/<uuid:client_id>/interactions")
def add_interaction(client_id: uuid.UUID):
    client = _client_or_404(client_id)
    contacts = db.session.scalars(select(ClientContact).where(ClientContact.client_id == client.id,
                                                              ClientContact.deleted_at.is_(None))).all()
    from sqlalchemy import text
    engs = db.session.execute(text("SELECT id, code, title FROM engagements WHERE client_id = :c AND deleted_at IS NULL"),
                              {"c": client.id}).mappings().all()
    f = _interaction_form(contacts, engs)
    if f.validate_on_submit():
        ist = ZoneInfo(current_app.config["TIMEZONE"])
        svc.add_interaction(client, {
            "kind": f.kind.data, "summary": f.summary.data, "next_follow_up": f.next_follow_up.data,
            "occurred_at": f.occurred_at.data.replace(tzinfo=ist),
            "contact_id": uuid.UUID(f.contact_id.data) if f.contact_id.data else None,
            "engagement_id": uuid.UUID(f.engagement_id.data) if f.engagement_id.data else None,
        }, current_user)
        db.session.commit()
        flash("Interaction logged.", "success")
    else:
        flash("Add a summary and date for the interaction.", "error")
    return redirect(url_for("clients.detail", client_id=client.id, _anchor="interactions"))


# ------------------------------------------------------------------ contacts

@bp.route("/clients/<uuid:client_id>/contacts/new", methods=["GET", "POST"])
@bp.route("/clients/<uuid:client_id>/contacts/<uuid:contact_id>", methods=["GET", "POST"])
def contact_form(client_id: uuid.UUID, contact_id: uuid.UUID | None = None):
    client = _client_or_404(client_id)
    contact = None
    if contact_id:
        contact = db.session.get(ClientContact, contact_id)
        if contact is None or contact.client_id != client.id or contact.deleted_at is not None:
            abort(404)
    form = ContactForm(obj=contact)
    if form.validate_on_submit():
        svc.save_contact(client, contact, form.data, current_user)
        db.session.commit()
        flash("Contact saved.", "success")
        return redirect(url_for("clients.detail", client_id=client.id, _anchor="contacts"))
    return render_template("clients/contact_form.html", form=form, client=client, contact=contact,
                           empty=EmptyForm())


@bp.post("/clients/<uuid:client_id>/contacts/<uuid:contact_id>/remove")
def remove_contact(client_id: uuid.UUID, contact_id: uuid.UUID):
    if not EmptyForm().validate_on_submit():
        abort(400)
    client = _client_or_404(client_id)
    contact = db.session.get(ClientContact, contact_id)
    if contact is None or contact.client_id != client.id:
        abort(404)
    svc.remove_contact(client, contact, current_user)
    db.session.commit()
    flash(f"Removed {contact.name}.", "success")
    return redirect(url_for("clients.detail", client_id=client.id, _anchor="contacts"))


# ------------------------------------------------------------------ vendors

@bp.get("/vendors")
def vendors():
    q = (request.args.get("q") or "").strip()
    show = request.args.get("show") if request.args.get("show") in ("active", "archived", "all") else "active"
    stmt = select(Vendor).where(Vendor.deleted_at.is_(None))
    if show == "active":
        stmt = stmt.where(Vendor.is_active.is_(True))
    elif show == "archived":
        stmt = stmt.where(Vendor.is_active.is_(False))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Vendor.name.ilike(like), Vendor.gstin.ilike(like), Vendor.phone.ilike(like),
                              Vendor.email.ilike(like)))
    page = db.paginate(stmt.order_by(Vendor.is_active.desc(), Vendor.name), per_page=25, error_out=False)
    return render_template("clients/vendors.html", page=page, q=q, show=show)


@bp.route("/vendors/new", methods=["GET", "POST"])
@bp.route("/vendors/<uuid:vendor_id>", methods=["GET", "POST"])
def vendor_form(vendor_id: uuid.UUID | None = None):
    vendor = db.session.get(Vendor, vendor_id) if vendor_id else None
    if vendor_id and (vendor is None or vendor.deleted_at is not None):
        abort(404)
    form = VendorForm(obj=vendor)
    dupes = []
    if form.validate_on_submit():
        try:
            svc.save_vendor(vendor, form.data, current_user, form.confirm_not_duplicate.data)
        except svc.PossibleDuplicate as exc:
            db.session.rollback()
            dupes = exc.dupes
        except svc.ClientError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            db.session.commit()
            flash("Vendor saved.", "success")
            return redirect(url_for("clients.vendors"))
    return render_template("clients/vendor_form.html", form=form, vendor=vendor, dupes=dupes)
