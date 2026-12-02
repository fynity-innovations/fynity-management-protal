import os
import uuid

from flask import Flask, g, render_template, request, url_for

from app.config import CONFIGS


def create_app(config_name: str | None = None) -> Flask:
    app = Flask(__name__)
    config_name = config_name or os.environ.get("FLASK_ENV", "development")
    app.config.from_object(CONFIGS[config_name])

    if not app.config["SECRET_KEY"]:
        raise RuntimeError("SECRET_KEY is not set (see .env.example)")
    if not app.config["SQLALCHEMY_DATABASE_URI"]:
        raise RuntimeError("DATABASE_URL is not set (see .env.example)")

    if config_name == "production":
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)   # real client IP behind the host's proxy

    from app.extensions import csrf, db, limiter, login_manager, migrate
    from app import models  # noqa: F401  register all tables on the metadata

    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)
    login_manager.init_app(app)
    limiter.init_app(app)

    from app.security import init_access_control
    init_access_control(app)

    _register_request_hooks(app)
    _register_jinja(app)
    _register_blueprints(app)
    _register_errors(app)
    _register_cli(app)
    return app


def _register_request_hooks(app: Flask) -> None:
    @app.before_request
    def assign_request_id():
        g.request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex

    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; script-src 'self'; "
            "form-action 'self'; frame-ancestors 'none'; base-uri 'self'")
        if request.endpoint not in ("static",):
            resp.headers.setdefault("Cache-Control", "no-store")        # don't cache private pages
        return resp


def _register_jinja(app: Flask) -> None:
    from datetime import datetime
    from decimal import Decimal
    from zoneinfo import ZoneInfo

    from flask_login import current_user

    from app.navigation import nav_for
    from app.utils.money import amount_in_words, format_date, format_inr

    ist = ZoneInfo(app.config["TIMEZONE"])

    def to_ist(value: datetime | None, fmt: str = "%d-%m-%Y %H:%M") -> str:
        return value.astimezone(ist).strftime(fmt) if value else ""

    app.jinja_env.filters["inr"] = lambda v, d=2: format_inr(v, d)
    app.jinja_env.filters["words"] = amount_in_words
    app.jinja_env.filters["dmy"] = format_date
    app.jinja_env.filters["ist"] = to_ist
    from datetime import date as _date
    app.jinja_env.filters["todate"] = lambda v: _date.fromisoformat(str(v)[:10])

    def _device(ua: str | None) -> str:
        """'Mozilla/5.0 (Windows NT 10.0 …) Chrome/…' -> 'Chrome on Windows'."""
        ua = ua or ""
        if not ua:
            return "Unknown device"
        browser = next((n for k, n in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"),
                                       ("HeadlessChrome", "Automated browser"), ("Chrome/", "Chrome"),
                                       ("Safari/", "Safari")) if k in ua), "Browser")
        os_ = next((n for k, n in (("Android", "Android phone"), ("iPhone", "iPhone"), ("iPad", "iPad"),
                                   ("Windows", "Windows"), ("Mac OS X", "Mac"), ("Linux", "Linux")) if k in ua), "")
        return f"{browser} on {os_}" if os_ else browser

    app.jinja_env.filters["device"] = _device
    app.jinja_env.filters["qty"] = lambda v: f"{Decimal(str(v)).normalize():f}"
    from app.services.audit import describe
    app.jinja_env.filters["describe"] = describe
    from app.utils.dates import duration_label
    app.jinja_env.globals["duration_label"] = duration_label
    app.jinja_env.filters["humanize"] = lambda s: (s or "").replace("_", " ").capitalize()

    @app.context_processor
    def layout_context():
        from datetime import timezone
        from app.utils.dates import duration_label
        unread, photo = 0, None
        if current_user.is_authenticated:
            from app.services.notify import unread_count
            from app.services.people import photo_file_id_for_user
            unread = unread_count(current_user.id)
            if photo_file_id_for_user(current_user):
                photo = url_for("files.my_photo")
        return {"nav": nav_for(current_user), "endpoint": request.endpoint or "",
                "now_utc": datetime.now(timezone.utc), "unread_notifications": unread,
                "my_photo_url": photo, "duration_label": duration_label}


def _register_blueprints(app: Flask) -> None:
    from app.blueprints.account import bp as account_bp
    from app.blueprints.agreements import bp as agreements_bp
    from app.blueprints.feedback import bp as feedback_bp
    from app.blueprints.mail import bp as mail_bp
    from app.blueprints.public import bp as public_bp
    from app.blueprints.students import bp as students_bp
    from app.blueprints.drive import bp as drive_bp
    from app.blueprints.auth import bp as auth_bp
    from app.blueprints.clients import bp as clients_bp
    from app.blueprints.files import bp as files_bp
    from app.blueprints.core import bp as core_bp
    from app.blueprints.dashboard import bp as dashboard_bp
    from app.blueprints.me import bp as me_bp
    from app.blueprints.settings import bp as settings_bp

    from app.blueprints.engagements import bp as engagements_bp
    from app.blueprints.finance import bp as finance_bp
    from app.blueprints.invoices import bp as invoices_bp
    from app.blueprints.employees import bp as employees_bp
    from app.blueprints.onboarding import bp as onboarding_bp
    from app.blueprints.notifications import bp as notifications_bp
    from app.blueprints.expenses import bp as expenses_bp
    from app.blueprints.payroll import bp as payroll_bp
    from app.blueprints.tasks import bp as tasks_bp
    from app.blueprints.attendance import bp as attendance_bp
    from app.blueprints.reports import bp as reports_bp
    from app.blueprints.calendar import bp as calendar_bp

    for bp in (core_bp, auth_bp, account_bp, dashboard_bp, settings_bp, me_bp, clients_bp, files_bp, finance_bp,
               invoices_bp, employees_bp, onboarding_bp, notifications_bp, expenses_bp, payroll_bp,
               tasks_bp, attendance_bp, reports_bp, calendar_bp, agreements_bp, feedback_bp, mail_bp,
               public_bp, students_bp, drive_bp):
        app.register_blueprint(bp)
    # One engagement blueprint serves all four types: /projects, /workshops, /programs, /events
    for etype, name in (("project", "projects"), ("workshop", "workshops"), ("program", "programs"),
                        ("event", "events")):
        app.register_blueprint(engagements_bp, name=name, url_prefix=f"/{name}", url_defaults={"etype": etype})


def _register_errors(app: Flask) -> None:
    messages = {
        400: ("Bad request", "The form was incomplete or expired. Go back and try again."),
        403: ("Not allowed", "Your account doesn't have access to this page."),
        404: ("Not found", "That page or record doesn't exist."),
        410: ("Link expired", "This link is no longer valid."),
        429: ("Too many attempts", "Please wait a minute and try again."),
        500: ("Something went wrong", "The error has been logged. Try again, or contact an administrator."),
    }

    def handler(code):
        def _render(_err):
            if code == 500:
                from app.extensions import db
                db.session.rollback()
            title, text = messages[code]
            return render_template("errors/error.html", code=code, title=title, text=text), code
        return _render

    for code in messages:
        app.register_error_handler(code, handler(code))


def _register_cli(app: Flask) -> None:
    from app.cli import register

    register(app)
