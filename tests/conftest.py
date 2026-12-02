"""Test setup: migrate a dedicated test database once, seed it, and roll back every test.

Run:  docker compose run --rm web pytest
"""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest
from flask_migrate import downgrade, upgrade
from sqlalchemy import select

from app import create_app
from app.extensions import db

TEST_ADMINS = "Roshan:roshan@example.com,Eswar:eswar@example.com,Abdul:abdul@example.com"


@pytest.fixture(scope="session")
def app():
    app = create_app("testing")
    with app.app_context():
        downgrade(revision="base")      # clean slate even if a previous run crashed
        upgrade()
        from app.cli import run_seed
        run_seed(TEST_ADMINS)
        db.session.remove()
    yield app


@pytest.fixture()
def session(app):
    """Each test runs in its own transaction that is rolled back afterwards."""
    ctx = app.app_context()
    ctx.push()
    yield db.session
    db.session.rollback()
    db.session.remove()
    ctx.pop()


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def outbox(app):
    box = app.extensions.setdefault("mail_outbox", [])
    box.clear()
    return box


PASSWORD = "Fynity2026secure"


def make_user(app, *, role="employee", status="active", password=PASSWORD, email=None, name="Test Person"):
    """Create and COMMIT a user (request handlers use their own DB session, so data must be committed)."""
    from app.models import User
    from app.security.passwords import hash_password
    with app.app_context():
        u = User(email=email or f"{uuid.uuid4().hex[:10]}@example.com", full_name=name, role=role, status=status,
                 password_hash=hash_password(password) if password else None)
        db.session.add(u)
        db.session.commit()
        return u.id, u.email


def admin_login(app, client, name="Roshan"):
    """Give a seeded founder a password and sign in."""
    from app.models import User
    from app.security.passwords import hash_password
    with app.app_context():
        u = db.session.scalars(select(User).where(User.full_name == name, User.role == "admin")).one()
        u.password_hash, u.status = hash_password(PASSWORD), "active"
        u.failed_login_count, u.locked_until, u.must_change_password = 0, None, False
        db.session.commit()
        email, uid = u.email, u.id
    res = client.post("/login", data={"email": email, "password": PASSWORD})
    assert res.status_code == 302, res.data[:500]
    return uid, email


def login(client, email, password=PASSWORD):
    return client.post("/login", data={"email": email, "password": password})


# ----------------------------------------------------------------- data helpers

@pytest.fixture()
def admin(session):
    from app.models import User
    return session.scalars(select(User).where(User.email == "roshan@example.com")).one()


@pytest.fixture()
def bank(session):
    from app.models import BankAccount
    return session.scalars(select(BankAccount)).first()


def category(session, code: str):
    from app.models import FinanceCategory
    return session.scalars(select(FinanceCategory).where(FinanceCategory.code == code)).one()


@pytest.fixture()
def engagement(session):
    from app.models import Client, Engagement
    c = Client(client_code=f"T{uuid.uuid4().hex[:6]}", name="Eswar College Of Engineering",
               normalized_name="eswar college of engineering", org_type="college")
    session.add(c)
    session.flush()
    e = Engagement(code=f"WS-T{uuid.uuid4().hex[:5]}", type="workshop", title="Generative AI Workshop",
                   client_id=c.id, contract_value=Decimal("30000"),
                   start_date=date(2026, 3, 2), end_date=date(2026, 3, 7))
    session.add(e)
    session.flush()
    return e
