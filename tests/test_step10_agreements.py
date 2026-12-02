"""Agreements on projects / workshops / programs / events and on employees & trainers, updatable by admins."""
from __future__ import annotations

import io

import pytest
from sqlalchemy import select

from app.extensions import db
from tests.conftest import login
from tests.test_step4_engagements import make_engagement
from tests.test_step6_people import PDF, register
from tests.test_step9_changes import _approve, admin  # noqa: F401  (fixture)


def _form(**over):
    data = {"title": "Workshop agreement", "agreement_no": "AGR-001", "status": "signed", "signed_on": "2026-03-01",
            "valid_from": "2026-03-02", "valid_until": "2027-03-01", "amount": "30000",
            "payment_terms": "50% advance, 50% on completion", "terms": "Two-day Python workshop for 60 students.",
            "notes": "Negotiated by Eswar."}
    data.update(over)
    return data


def test_engagement_agreement_add_update_and_history(app, admin):
    from app.models import ActivityLog, Agreement, FileLink
    eng = make_engagement(app, admin, "workshop")
    page = admin.get(f"/workshops/{eng.id}?tab=agreement").data
    assert b"No agreement yet" in page and b"Add agreement" in page
    form = admin.get(f"/agreements/engagement/{eng.id}").data.decode()
    assert "30000" in form and eng.title in form                               # pre-filled from the workshop

    res = admin.post(f"/agreements/engagement/{eng.id}",
                     data=_form(file=(io.BytesIO(PDF), "signed-v1.pdf")), content_type="multipart/form-data")
    assert res.status_code == 302 and f"/workshops/{eng.id}" in res.headers["Location"]
    res = admin.post(f"/agreements/engagement/{eng.id}",
                     data=_form(amount="32000", file=(io.BytesIO(PDF + b" "), "signed-v2.pdf")),
                     content_type="multipart/form-data")
    assert res.status_code == 302

    with app.app_context():
        ag = db.session.scalars(select(Agreement).where(Agreement.entity_id == eng.id)).one()
        assert ag.amount == 32000 and ag.status == "signed"
        links = db.session.scalars(select(FileLink).where(FileLink.entity_id == eng.id,
                                                          FileLink.category == "agreement")).all()
        assert len(links) == 2                                                  # earlier copy kept
        actions = [a.action for a in db.session.scalars(select(ActivityLog).where(ActivityLog.entity_id == eng.id))]
        assert "create_agreement" in actions and "update_agreement" in actions

    page = admin.get(f"/workshops/{eng.id}?tab=agreement").data.decode()
    assert "signed-v1.pdf" in page and "signed-v2.pdf" in page and "Earlier version" in page and "Current" in page
    assert "32,000.00" in page and "Update agreement" in page
    assert "Agreement: " in admin.get(f"/workshops/{eng.id}").data.decode()


@pytest.mark.parametrize("etype", ["project", "program", "event"])
def test_every_engagement_type_has_agreement_tab(app, admin, etype):
    eng = make_engagement(app, admin, etype)
    prefix = {"project": "projects", "program": "programs", "event": "events"}[etype]
    assert admin.post(f"/agreements/engagement/{eng.id}", data=_form(status="sent", signed_on="")).status_code == 302
    page = admin.get(f"/{prefix}/{eng.id}?tab=agreement").data
    assert b"Sent for signature" in page and b"AGR-001" in page


def test_agreement_validation(app, admin):
    eng = make_engagement(app, admin, "project")
    page = admin.post(f"/agreements/engagement/{eng.id}", data=_form(signed_on="")).data
    assert b"Enter the date the agreement was signed" in page
    page = admin.post(f"/agreements/engagement/{eng.id}", data=_form(valid_until="2026-01-01")).data
    assert b"can&#39;t be before" in page or b"can't be before" in page
    assert admin.get(f"/agreements/engagement/{eng.id}x").status_code == 404
    assert admin.get("/agreements/client/00000000-0000-0000-0000-000000000000").status_code == 404


def test_trainer_agreement_visible_to_trainer_not_editable(app, admin, outbox):
    _, email, app_id = register(app, admin, outbox, token="signup")
    emp = _approve(app, admin, outbox, app_id)
    res = admin.post(f"/agreements/employee/{emp.id}",
                     data=_form(title="Trainer agreement", amount="2500", payment_terms="₹2,500 per training day",
                                terms="Deliver assigned workshops.", notes="Secret internal note",
                                file=(io.BytesIO(PDF), "trainer-agreement.pdf")),
                     content_type="multipart/form-data")
    assert res.status_code == 302 and f"/employees/{emp.id}" in res.headers["Location"]
    assert b"trainer-agreement.pdf" in admin.get(f"/employees/{emp.id}?tab=agreement").data

    me = app.test_client()
    login(me, email)
    page = me.get("/me/profile").data.decode()
    assert "Deliver assigned workshops." in page and "per training day" in page and "trainer-agreement.pdf" in page
    assert "Secret internal note" not in page and "Update agreement" not in page
    from app.models import Agreement
    with app.app_context():
        file_id = db.session.scalars(select(Agreement.file_id).where(Agreement.entity_id == emp.id)).one()
    assert me.get(f"/files/{file_id}").status_code == 200                       # can open their own copy
    assert me.get("/agreements/").status_code in (302, 403)
    assert me.post(f"/agreements/employee/{emp.id}", data=_form()).status_code in (302, 403)


def test_register_lists_and_filters(app, admin):
    with_ag = make_engagement(app, admin, "workshop")
    without = make_engagement(app, admin, "event")
    admin.post(f"/agreements/engagement/{with_ag.id}", data=_form())
    page = admin.get("/agreements/").data.decode()
    assert with_ag.title in page and without.title in page and "No agreement yet" in page
    missing = admin.get("/agreements/?status=missing").data.decode()
    assert without.title in missing and with_ag.title not in missing
    ws = admin.get("/agreements/?kind=workshop&status=signed").data.decode()
    assert with_ag.title in ws and without.title not in ws
    assert admin.get("/agreements/?kind=nope&status=bad&q=%25").status_code == 200
