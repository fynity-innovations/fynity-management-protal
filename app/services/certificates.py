"""Certificate PDFs from the admin's own design, and sending them by email in batches.

Design: the admin uploads a PDF (made in Canva / Illustrator …) with blank space for the student's name and the
certificate ID, then places those two texts in the editor (font, size, bold, italic, colour, alignment). Every
certificate is rendered on the fly: the text is drawn with ReportLab and merged onto page 1 with pypdf.

Sending: the admin picks how many students to send to now and which mail account to use (each Brevo account has
a daily limit). The chosen certificates are marked 'queued' and a background thread sends them one by one,
recording sent / failed (+ reason) on each. If the account runs out for the day, the rest go back to 'not sent'.
"""
from __future__ import annotations

import io
import math
import threading
from datetime import datetime, timezone
from pathlib import Path

from flask import current_app
from sqlalchemy import func, select, text, update

from app.extensions import db
from app.models import Certificate, CertTemplate, File, RegForm, RegSubmission
from app.services import audit
from app.services.storage import StorageError, read_bytes, save_bytes, save_upload


class CertError(ValueError):
    pass


# ------------------------------------------------------------------ fonts (app/static/fonts/cert, SIL OFL)

FONTS: dict[str, dict] = {
    "GreatVibes": {"label": "Great Vibes (script)", "r": "GreatVibes-Regular"},
    "PinyonScript": {"label": "Pinyon Script (script)", "r": "PinyonScript-Regular"},
    "AlexBrush": {"label": "Alex Brush (script)", "r": "AlexBrush-Regular"},
    "Allura": {"label": "Allura (script)", "r": "Allura-Regular"},
    "Parisienne": {"label": "Parisienne (script)", "r": "Parisienne-Regular"},
    "DancingScript": {"label": "Dancing Script", "r": "DancingScript-Regular", "b": "DancingScript-Bold"},
    "Cinzel": {"label": "Cinzel (classic capitals)", "r": "Cinzel-Regular", "b": "Cinzel-Bold"},
    "PlayfairDisplay": {"label": "Playfair Display (elegant serif)", "r": "PlayfairDisplay-Regular",
                        "b": "PlayfairDisplay-Bold", "i": "PlayfairDisplay-Italic", "bi": "PlayfairDisplay-BoldItalic"},
    "LibreBaskerville": {"label": "Libre Baskerville (serif)", "r": "LibreBaskerville-Regular",
                         "b": "LibreBaskerville-Bold", "i": "LibreBaskerville-Italic"},
    "OldStandard": {"label": "Old Standard (traditional serif)", "r": "OldStandard-Regular", "b": "OldStandard-Bold",
                    "i": "OldStandard-Italic"},
    "Montserrat": {"label": "Montserrat (modern sans)", "r": "Montserrat-Regular", "b": "Montserrat-Bold",
                   "i": "Montserrat-Italic", "bi": "Montserrat-BoldItalic"},
    "Lato": {"label": "Lato (clean sans)", "r": "Lato-Regular", "b": "Lato-Bold", "i": "Lato-Italic",
             "bi": "Lato-BoldItalic"},
}
_registered: set[str] = set()
_reg_lock = threading.Lock()


def font_dir() -> Path:
    return Path(current_app.static_folder) / "fonts" / "cert"


def _font_file(family: str, bold: bool, italic: bool) -> tuple[str, bool, bool]:
    """(file stem, fake_bold, fake_italic): the real variant when the family has one, otherwise drawn effects."""
    f = FONTS.get(family) or FONTS["PlayfairDisplay"]
    want = "bi" if bold and italic else "b" if bold else "i" if italic else "r"
    if want in f:
        return f[want], False, False
    if want == "bi" and "b" in f:
        return f["b"], False, True
    if want == "bi" and "i" in f:
        return f["i"], True, False
    return f["r"], bold, italic


def _register(stem: str) -> str:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    with _reg_lock:
        if stem not in _registered:
            pdfmetrics.registerFont(TTFont(stem, str(font_dir() / f"{stem}.ttf")))
            _registered.add(stem)
    return stem


# ------------------------------------------------------------------ layout

DEFAULT_LAYOUT = {
    "name": {"x": 0.5, "y": 0.52, "size": 40, "font": "GreatVibes", "bold": False, "italic": False,
             "color": "#1d1150", "align": "center", "upper": False, "max_w": 0.7},
    "code": {"x": 0.5, "y": 0.9, "size": 12, "font": "Montserrat", "bold": True, "italic": False,
             "color": "#333333", "align": "center", "upper": False, "max_w": 0.5, "prefix": "Certificate ID: "},
    "show_code": True,
}


def _clean_box(raw: dict, base: dict) -> dict:
    out = dict(base)
    for k in ("x", "y", "max_w"):
        try:
            out[k] = min(max(float(raw.get(k, base[k])), 0.0), 1.0)
        except (TypeError, ValueError):
            pass
    try:
        out["size"] = min(max(float(raw.get("size", base["size"])), 4), 300)
    except (TypeError, ValueError):
        pass
    if raw.get("font") in FONTS:
        out["font"] = raw["font"]
    c = str(raw.get("color") or "")
    if len(c) == 7 and c.startswith("#") and all(ch in "0123456789abcdefABCDEF" for ch in c[1:]):
        out["color"] = c
    out["align"] = raw.get("align") if raw.get("align") in ("left", "center", "right") else base["align"]
    for k in ("bold", "italic", "upper"):
        if k in raw:
            out[k] = bool(raw[k]) and raw[k] not in ("0", "false", "off")
    if "prefix" in base:
        out["prefix"] = str(raw.get("prefix", base["prefix"]))[:60]
    return out


def layout_of(tpl: CertTemplate | None) -> dict:
    lay = (tpl.layout if tpl else None) or {}
    return {"name": _clean_box(lay.get("name") or {}, DEFAULT_LAYOUT["name"]),
            "code": _clean_box(lay.get("code") or {}, DEFAULT_LAYOUT["code"]),
            "show_code": bool(lay.get("show_code", True))}


def template_for(form_id) -> CertTemplate | None:
    return db.session.scalar(select(CertTemplate).where(CertTemplate.form_id == form_id))


# ------------------------------------------------------------------ upload the design

def save_design(form: RegForm, upload, actor) -> CertTemplate:
    from pypdf import PdfReader
    try:
        f = save_upload(upload, allowed={"application/pdf"}, max_bytes=15 * 1024 * 1024, folder="cert-templates",
                        sensitivity="internal", actor=actor)
    except StorageError as exc:
        raise CertError(str(exc)) from exc
    data = read_bytes(f)
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise CertError("This PDF is password-protected. Export it again without a password.")
        box = reader.pages[0].mediabox
        w, h = float(box.width), float(box.height)
    except CertError:
        raise
    except Exception as exc:                                   # noqa: BLE001 — broken / unusual PDFs
        raise CertError("That PDF couldn't be read. Export the design again as a standard PDF.") from exc
    preview = save_bytes(_render_png(data), name=f"{form.token}-preview.png", mime="image/png",
                         folder="cert-templates", actor=actor)
    tpl = template_for(form.id)
    creating = tpl is None
    if creating:
        tpl = CertTemplate(form_id=form.id, created_by=actor.id, layout=DEFAULT_LAYOUT,
                           email_subject=DEFAULT_SUBJECT, email_message=DEFAULT_MESSAGE)
        db.session.add(tpl)
    tpl.file_id, tpl.preview_file_id, tpl.page_w, tpl.page_h = f.id, preview.id, w, h
    tpl.updated_by = actor.id
    db.session.flush()
    audit.record("upload_design" if creating else "replace_design", "cert_template", tpl.id, module="students",
                 actor=actor, new={"form": form.title, "size": f"{w:.0f}×{h:.0f} pt"})
    return tpl


def _render_png(pdf: bytes, width_px: int = 1400) -> bytes:
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(pdf)
    try:
        page = doc[0]
        scale = width_px / page.get_width()
        img = page.render(scale=scale).to_pil()
        out = io.BytesIO()
        img.convert("RGB").save(out, "PNG", optimize=True)
        return out.getvalue()
    finally:
        doc.close()


def save_layout(tpl: CertTemplate, posted: dict, actor) -> None:
    def box(prefix):
        return {k: posted.get(f"{prefix}_{k}") for k in ("x", "y", "size", "font", "color", "align", "max_w", "prefix")
                if posted.get(f"{prefix}_{k}") is not None} | {
            k: posted.get(f"{prefix}_{k}") == "on" for k in ("bold", "italic", "upper")}
    tpl.layout = {"name": _clean_box(box("name"), DEFAULT_LAYOUT["name"]),
                  "code": _clean_box(box("code"), DEFAULT_LAYOUT["code"]),
                  "show_code": posted.get("show_code") == "on"}
    tpl.updated_by = actor.id
    audit.record("update_layout", "cert_template", tpl.id, module="students", actor=actor, new=tpl.layout)


# ------------------------------------------------------------------ render

def _draw(c, text_value: str, box: dict, page_w: float, page_h: float) -> None:
    from reportlab.lib.colors import HexColor
    from reportlab.pdfbase.pdfmetrics import stringWidth
    if not text_value:
        return
    if box.get("upper"):
        text_value = text_value.upper()
    stem, fake_bold, fake_italic = _font_file(box["font"], box.get("bold"), box.get("italic"))
    font = _register(stem)
    size = float(box["size"])
    max_w = box.get("max_w", 0.8) * page_w
    width = stringWidth(text_value, font, size)
    if max_w and width > max_w:                     # long names shrink to fit the space
        size = size * max_w / width
        width = max_w
    x, y = box["x"] * page_w, page_h - box["y"] * page_h
    left = x - width / 2 if box["align"] == "center" else x - width if box["align"] == "right" else x
    color = HexColor(box["color"])
    c.saveState()
    c.translate(left, y)
    if fake_italic:
        c.transform(1, 0, math.tan(math.radians(12)), 1, 0, 0)
    t = c.beginText(0, 0)
    t.setFont(font, size)
    c.setFillColor(color)
    c.setStrokeColor(color)
    if fake_bold:
        t.setTextRenderMode(2)                      # fill + stroke = heavier strokes
        c.setLineWidth(max(size * 0.028, 0.3))
    t.textOut(text_value)
    c.drawText(t)
    c.restoreState()


def render(tpl: CertTemplate, name: str, code: str) -> bytes:
    """Certificate PDF: the design with the name and ID drawn on page 1."""
    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfgen import canvas
    lay = layout_of(tpl)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(tpl.page_w, tpl.page_h))
    _draw(c, name, lay["name"], tpl.page_w, tpl.page_h)
    if lay["show_code"]:
        _draw(c, f"{lay['code'].get('prefix', '')}{code}", lay["code"], tpl.page_w, tpl.page_h)
    c.showPage()
    c.save()
    overlay = PdfReader(io.BytesIO(buf.getvalue())).pages[0]
    design = PdfReader(io.BytesIO(read_bytes(db.session.get(File, tpl.file_id))))
    out = PdfWriter()
    for i, page in enumerate(design.pages):
        if i == 0:
            page.merge_page(overlay)
        out.add_page(page)
    out.add_metadata({"/Title": f"Certificate {code} – {name}", "/Author": "Fynity Innovations LLP"})
    data = io.BytesIO()
    out.write(data)
    return data.getvalue()


def certificate_pdf(cert: Certificate) -> bytes | None:
    """None when the form has no design uploaded."""
    tpl = template_for(cert.form_id) if cert.form_id else None
    if tpl is None:
        return None
    return render(tpl, cert.student_name, cert.cert_no)


def pdf_name(cert: Certificate) -> str:
    safe = "".join(ch for ch in cert.student_name if ch.isalnum() or ch in " -").strip().replace(" ", "-")[:60]
    return f"Certificate-{cert.cert_no}-{safe or 'student'}.pdf"


# ------------------------------------------------------------------ email text

DEFAULT_SUBJECT = "Your certificate – {event}"
DEFAULT_MESSAGE = ("Dear {name},\n\n"
                   "Congratulations! Thank you for being part of {event}. Your certificate is attached to this email.\n\n"
                   "Certificate ID: {code}\n\n"
                   "Anyone can check that your certificate is genuine: open {verify_link} or go to our verification "
                   "page and enter the certificate ID. You can also download your certificate again from there.\n\n"
                   "We wish you all the best for the future.")
PLACEHOLDERS = {"{name}": "student's name", "{event}": "event name", "{code}": "certificate ID",
                "{college}": "college", "{verify_link}": "verification link"}


def fill(template: str, cert: Certificate, form: RegForm | None) -> str:
    from app.utils.params import absolute_url
    first = " ".join(w.capitalize() for w in cert.student_name.split()) if cert.student_name else "Student"
    values = {"{name}": first, "{event}": cert.event_name, "{code}": cert.cert_no,
              "{college}": (form.college_name if form else None) or "",
              "{verify_link}": absolute_url("public.verify_cert", cert_no=cert.cert_no)}
    out = template or ""
    for k, v in values.items():
        out = out.replace(k, v)
    return out


# ------------------------------------------------------------------ who still needs it

def _student_email(cert: Certificate) -> str | None:
    if cert.submission_id:
        sub = db.session.get(RegSubmission, cert.submission_id)
        if sub and sub.email:
            return sub.email
    return None


def send_counts(form_id) -> dict:
    rows = dict(db.session.execute(select(Certificate.email_status, func.count()).where(
        Certificate.form_id == form_id, Certificate.status == "valid").group_by(Certificate.email_status)).all())
    out = {k: rows.get(k, 0) for k in ("not_sent", "queued", "sending", "sent", "failed")}
    out["total"] = sum(out.values())
    out["remaining"] = out["not_sent"] + out["failed"]
    out["in_progress"] = out["queued"] + out["sending"]
    out["no_email"] = db.session.scalar(
        select(func.count()).select_from(Certificate).join(RegSubmission, RegSubmission.id == Certificate.submission_id,
                                                           isouter=True)
        .where(Certificate.form_id == form_id, Certificate.status == "valid",
               Certificate.email_status.in_(("not_sent", "failed")),
               (RegSubmission.email.is_(None)) | (RegSubmission.email == ""))) or 0
    return out


def queue(form: RegForm, *, count: int | None = None, ids: list | None = None, account_id=None,
          include_failed: bool = True, subject: str, message: str, actor) -> int:
    """Mark up to `count` unsent certificates (or exactly `ids`) as queued for sending. Returns how many."""
    from app.services import outbox
    tpl = template_for(form.id)
    if tpl is None:
        raise CertError("Upload the certificate design first.")
    if not subject.strip() or not message.strip():
        raise CertError("Write the email subject and message.")
    tpl.email_subject, tpl.email_message = subject.strip(), message.strip()
    states = ("not_sent", "failed") if include_failed else ("not_sent",)
    stmt = (select(Certificate).join(RegSubmission, RegSubmission.id == Certificate.submission_id)
            .where(Certificate.form_id == form.id, Certificate.status == "valid", RegSubmission.email.is_not(None),
                   RegSubmission.email != "").order_by(Certificate.cert_no))
    if ids:
        stmt = stmt.where(Certificate.id.in_(ids), Certificate.email_status.in_(("not_sent", "failed", "sent")))
    else:
        stmt = stmt.where(Certificate.email_status.in_(states))
        if count is not None:
            if count < 1:
                raise CertError("Enter how many students to send to.")
            stmt = stmt.limit(count)
    certs = db.session.scalars(stmt).all()
    if not certs:
        raise CertError("Nothing to send — every certificate with an email address has already been sent.")
    if account_id:
        left = next((u["left"] for u in outbox.account_usage() if str(u["account"].id) == str(account_id)), None)
        if left is None:
            raise CertError("Choose an active mail account.")
        if left < len(certs):
            raise CertError(f"That account can send only {left} more email{'s' if left != 1 else ''} today. "
                            f"Lower the number or choose another account.")
    now = datetime.now(timezone.utc)
    for c in certs:
        c.email_status, c.email_error, c.send_account_id, c.queued_at = "queued", None, account_id, now
    audit.record("queue_certificates", "reg_form", form.id, module="students", actor=actor,
                 new={"count": len(certs), "account_id": account_id})
    return len(certs)


# ------------------------------------------------------------------ the sender (background thread)

_running: set = set()
_run_lock = threading.Lock()


def start_worker(form_id, actor_id=None) -> None:
    """Send everything queued for this form. Synchronous in tests (CERT_SEND_SYNC)."""
    app = current_app._get_current_object()
    if app.config.get("CERT_SEND_SYNC"):
        _work(app, form_id, actor_id)
        return
    with _run_lock:
        if form_id in _running:
            return
        _running.add(form_id)
    t = threading.Thread(target=_thread, args=(app, form_id, actor_id), daemon=True, name=f"cert-send-{form_id}")
    t.start()


def _thread(app, form_id, actor_id):
    try:
        _work(app, form_id, actor_id)
    finally:
        with _run_lock:
            _running.discard(form_id)


def is_running(form_id) -> bool:
    return form_id in _running


def _claim(form_id):
    """Take the next queued certificate (safe with several workers)."""
    return db.session.execute(text(
        "UPDATE certificates SET email_status = 'sending' WHERE id = ("
        " SELECT id FROM certificates WHERE form_id = :f AND email_status = 'queued'"
        " ORDER BY cert_no LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING id"), {"f": form_id}).scalar()


def _work(app, form_id, actor_id):
    from app.models import User
    from app.services import outbox
    base = (app.config.get("APP_BASE_URL") or "http://localhost").rstrip("/")
    ctx = app.test_request_context(base_url=base) if not app.config.get("CERT_SEND_SYNC") else None
    if ctx:
        ctx.push()
    try:
        form = db.session.get(RegForm, form_id)
        tpl = template_for(form_id)
        actor = db.session.get(User, actor_id) if actor_id else None
        if form is None or tpl is None:
            return
        while True:
            cid = _claim(form_id)
            db.session.commit()
            if cid is None:
                break
            cert = db.session.get(Certificate, cid)
            try:
                outbox.pick_account(cert.send_account_id)
            except outbox.QuotaExhausted as exc:
                # out of quota: put this one and the rest back so they show as remaining
                db.session.execute(update(Certificate).where(
                    Certificate.form_id == form_id, Certificate.email_status.in_(("queued", "sending")))
                    .values(email_status="not_sent", email_error=str(exc)))
                db.session.commit()
                break
            to = _student_email(cert)
            try:
                pdf = render(tpl, cert.student_name, cert.cert_no)
                log = outbox.send(
                    to=to or "", subject=fill(tpl.email_subject or DEFAULT_SUBJECT, cert, form),
                    message=fill(tpl.email_message or DEFAULT_MESSAGE, cert, form), kind="certificate",
                    attachments=[(pdf_name(cert), pdf, "application/pdf")],
                    facts=[("Certificate ID", cert.cert_no), ("Event", cert.event_name)],
                    button=("Verify certificate", fill("{verify_link}", cert, form)), badge="Certificate",
                    actor=actor, account_id=cert.send_account_id, certificate_id=cert.id,
                    engagement_id=form.engagement_id)
                status, error = log.status, log.error
            except outbox.OutboxError as exc:
                status, error = "failed", str(exc)
            except Exception as exc:                           # noqa: BLE001 — one bad record mustn't stop the batch
                app.logger.exception("certificate %s failed", cert.cert_no)
                status, error = "failed", f"Couldn't create the PDF: {exc}"[:300]
            cert.email_status = "sent" if status == "sent" else "failed"
            cert.email_error = None if status == "sent" else (error or "Unknown error")
            cert.email_to = to
            if status == "sent":
                cert.emailed_at = datetime.now(timezone.utc)
            db.session.commit()
    finally:
        db.session.remove() if ctx else None
        if ctx:
            ctx.pop()


def resume(form_id) -> int:
    """Put certificates stuck in 'sending' (server restarted mid-batch) back in the queue."""
    n = db.session.execute(update(Certificate).where(Certificate.form_id == form_id,
                                                     Certificate.email_status == "sending")
                           .values(email_status="queued")).rowcount or 0
    return n


def cancel_queue(form_id) -> int:
    return db.session.execute(update(Certificate).where(Certificate.form_id == form_id,
                                                        Certificate.email_status == "queued")
                              .values(email_status="not_sent")).rowcount or 0
