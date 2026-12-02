"""Step 2 acceptance tests: sign-in, links, sessions, roles, equal admins, audit."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.extensions import db
from tests.conftest import PASSWORD, admin_login, login, make_user

FOUNDERS = ["Roshan", "Eswar", "Abdul"]


def _link(outbox) -> str:
    assert outbox, "no email sent"
    url = re.search(r"https?://\S+", outbox[-1]["body"]).group(0)
    return url.split("portal.test", 1)[-1]


# ------------------------------------------------------------------ access basics

def test_pages_require_sign_in(client):
    res = client.get("/dashboard/")
    assert res.status_code == 302 and "/login?next=/dashboard/" in res.headers["Location"]


def test_security_headers(client):
    res = client.get("/login")
    assert res.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in res.headers["Content-Security-Policy"]
    assert res.headers["Cache-Control"] == "no-store"


# ------------------------------------------------------------------ sign-in

def test_admin_signs_in_to_dashboard(app, client):
    admin_login(app, client, "Roshan")
    res = client.get("/dashboard/")
    assert res.status_code == 200 and b"Good to see you, Roshan" in res.data


def test_wrong_password_and_unknown_email_look_identical(app, client):
    _, email = make_user(app)
    a = login(client, email, "wrong-password-1")
    b = login(client, "nobody@example.com", "wrong-password-1")
    assert a.status_code == b.status_code == 200
    assert b"Incorrect email or password." in a.data and b"Incorrect email or password." in b.data


def test_account_locks_after_five_failures(app, client):
    from app.models import LoginHistory
    uid, email = make_user(app)
    for _ in range(5):
        login(client, email, "wrong-password-1")
    res = login(client, email, PASSWORD)          # correct password, but locked
    assert res.status_code == 200 and b"Too many failed attempts" in res.data
    with app.app_context():
        reasons = db.session.scalars(select(LoginHistory.failure_reason).where(LoginHistory.user_id == uid)).all()
    assert "bad_password_locked" in reasons and "locked" in reasons


def test_open_redirect_is_blocked(app, client):
    _, email = make_user(app, role="employee")
    res = client.post("/login?next=//evil.example/x", data={"email": email, "password": PASSWORD})
    assert res.headers["Location"].endswith("/me/")


def test_deactivated_user_cannot_sign_in(app, client):
    _, email = make_user(app, status="deactivated")
    res = login(client, email)
    assert b"not active" in res.data


# ------------------------------------------------------------------ password set-up / reset links

def test_new_admin_sets_password_via_link_once(app, client, outbox):
    from app.models import User
    uid, email = make_user(app, role="employee", status="pending_setup", password=None, name="New Trainer")
    admin_login(app, client)
    client.post(f"/settings/users/{uid}/send-link")
    link = _link(outbox)
    assert "/setup-password/" in link and outbox[-1]["to"] == email

    anon = app.test_client()
    assert anon.get(link).status_code == 200
    res = anon.post(link, data={"password": "NewTrainer2026", "confirm": "NewTrainer2026"})
    assert res.status_code == 302
    with app.app_context():
        assert db.session.get(User, uid).status == "active"
    assert login(anon, email, "NewTrainer2026").status_code == 302
    assert app.test_client().get(link).status_code == 410          # single use


def test_weak_password_rejected(app, client, outbox):
    uid, _ = make_user(app, status="pending_setup", password=None)
    admin_login(app, client)
    client.post(f"/settings/users/{uid}/send-link")
    res = app.test_client().post(_link(outbox), data={"password": "short", "confirm": "short"})
    assert b"at least 10 characters" in res.data


def test_expired_link_rejected(app, client, outbox):
    from app.models import AuthToken
    uid, _ = make_user(app, status="pending_setup", password=None)
    admin_login(app, client)
    client.post(f"/settings/users/{uid}/send-link")
    with app.app_context():
        tok = db.session.scalars(select(AuthToken).where(AuthToken.user_id == uid)).one()
        tok.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.session.commit()
    assert app.test_client().get(_link(outbox)).status_code == 410


def test_forgot_password_does_not_reveal_accounts(app, client, outbox):
    res = client.post("/forgot-password", data={"email": "nobody@example.com"}, follow_redirects=True)
    assert b"If that email belongs to an account" in res.data and outbox == []
    _, email = make_user(app)
    client.post("/forgot-password", data={"email": email})
    assert "/reset-password/" in _link(outbox)


def test_reset_signs_out_other_devices(app, client, outbox):
    _, email = make_user(app)
    device_a = app.test_client()
    login(device_a, email)
    assert device_a.get("/me/").status_code == 200
    client.post("/forgot-password", data={"email": email})
    app.test_client().post(_link(outbox), data={"password": "Brandnew2026x", "confirm": "Brandnew2026x"})
    assert device_a.get("/me/").status_code == 302                  # kicked out


# ------------------------------------------------------------------ sessions & account page

def test_change_password_keeps_this_session_kills_others(app):
    _, email = make_user(app)
    a, b = app.test_client(), app.test_client()
    login(a, email)
    login(b, email)
    res = a.post("/account/password", data={"current": PASSWORD, "password": "Changed2026pw", "confirm": "Changed2026pw"})
    assert res.status_code == 302
    assert a.get("/me/").status_code == 200
    assert b.get("/me/").status_code == 302


def test_wrong_current_password_rejected(app, client):
    _, email = make_user(app)
    login(client, email)
    res = client.post("/account/password", data={"current": "nope-nope-1", "password": "Changed2026pw",
                                                 "confirm": "Changed2026pw"})
    assert b"current password is incorrect" in res.data


def test_logout_revokes_server_session(app, client):
    from app.models import UserSession
    uid, email = make_user(app)
    login(client, email)
    client.post("/logout")
    with app.app_context():
        rows = db.session.scalars(select(UserSession).where(UserSession.user_id == uid)).all()
    assert rows and all(r.revoked_at is not None for r in rows)


def test_forced_password_change_redirects(app, client):
    from app.models import User
    uid, email = make_user(app)
    with app.app_context():
        db.session.get(User, uid).must_change_password = True
        db.session.commit()
    login(client, email)
    res = client.get("/me/")
    assert res.status_code == 302 and "/account/" in res.headers["Location"]


# ------------------------------------------------------------------ roles: equal admins, restricted employees

def _admin_get_urls(app, some_user_id):
    urls = []
    for rule in app.url_map.iter_rules():
        if not rule.endpoint.startswith(("dashboard.", "settings.")) or "GET" not in rule.methods:
            continue
        args = {"user_id": some_user_id} if "user_id" in rule.arguments else {}
        if set(rule.arguments) - set(args):
            continue
        with app.test_request_context():
            from flask import url_for
            urls.append(url_for(rule.endpoint, **args).replace("http://portal.test", ""))
    assert len(urls) >= 4
    return urls


@pytest.mark.parametrize("founder", FOUNDERS)
def test_every_founder_has_identical_full_access(app, founder):
    client = app.test_client()
    uid, _ = admin_login(app, client, founder)
    for url in _admin_get_urls(app, uid):
        assert client.get(url).status_code == 200, f"{founder} blocked from {url}"


def test_employee_is_denied_every_admin_page(app, client):
    uid, email = make_user(app)
    login(client, email)
    for url in _admin_get_urls(app, uid):
        assert client.get(url).status_code == 403, f"employee reached {url}"
    # and admin actions (POST) are refused server-side
    assert client.post(f"/settings/users/{uid}/deactivate", data={"reason": "x"}).status_code == 403
    assert client.post(f"/settings/users/{uid}/send-link").status_code == 403


def test_employee_lands_on_own_workspace(app, client):
    _, email = make_user(app)
    res = login(client, email)
    assert res.headers["Location"].endswith("/me/")
    assert client.get("/me/").status_code == 200


# ------------------------------------------------------------------ admin actions + audit

def test_deactivation_needs_reason_signs_out_and_is_audited(app, client):
    from app.models import ActivityLog, User
    uid, email = make_user(app, name="Leaving Trainer")
    victim = app.test_client()
    login(victim, email)
    admin_login(app, client, "Eswar")

    res = client.post(f"/settings/users/{uid}/deactivate", data={"reason": ""}, follow_redirects=True)
    assert b"A reason is required" in res.data

    client.post(f"/settings/users/{uid}/deactivate", data={"reason": "Contract ended"})
    assert victim.get("/me/").status_code == 302                    # signed out everywhere
    with app.app_context():
        assert db.session.get(User, uid).status == "deactivated"
        log = db.session.scalars(select(ActivityLog).where(ActivityLog.entity_id == uid,
                                                           ActivityLog.action == "deactivate")).one()
        assert log.reason == "Contract ended" and log.actor_name == "Eswar"
        assert log.old_values == {"status": "active"} and log.new_values == {"status": "deactivated"}


def test_admin_cannot_deactivate_self(app, client):
    uid, _ = admin_login(app, client, "Abdul")
    res = client.post(f"/settings/users/{uid}/deactivate", data={"reason": "test"}, follow_redirects=True)
    assert b"can&#39;t deactivate your own account" in res.data


def test_edit_user_logs_old_and_new_values_without_secrets(app, client):
    from app.models import ActivityLog
    uid, _ = make_user(app, name="Typo Nmae")
    admin_login(app, client)
    client.post(f"/settings/users/{uid}/edit", data={"full_name": "Typo Name", "email": f"fixed-{uid.hex[:6]}@example.com",
                                                     "phone": ""})
    with app.app_context():
        log = db.session.scalars(select(ActivityLog).where(ActivityLog.entity_id == uid,
                                                           ActivityLog.action == "update")).one()
    assert log.old_values["full_name"] == "Typo Nmae" and log.new_values["full_name"] == "Typo Name"
    assert not any("password" in k for k in (log.new_values or {}))


def test_activity_log_page_filters(app, client):
    admin_login(app, client)
    assert client.get("/settings/activity?module=auth&action=login").status_code == 200
    assert client.get("/settings/activity?q=not-a-uuid").status_code == 200
