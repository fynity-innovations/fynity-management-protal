"""Fynity Drive: folders, uploads of any type, sharing with a team or a trainer, access rules."""
from __future__ import annotations

import io

from sqlalchemy import select

from app.extensions import db
from tests.conftest import login
from tests.test_step4_engagements import make_engagement
from tests.test_step6_people import register
from tests.test_step9_changes import _approve, admin  # noqa: F401  (fixture)


def _trainer(app, admin, outbox):
    _, email, app_id = register(app, admin, outbox, token="signup")
    emp = _approve(app, admin, outbox, app_id)
    me = app.test_client()
    login(me, email)
    return emp, me


def _folder(app, name):
    from app.models import DriveFolder
    with app.app_context():
        return db.session.scalars(select(DriveFolder).where(DriveFolder.name == name)).one().id


def test_drive_sharing_and_access(app, admin, outbox):
    from app.models import DriveFile
    t1, me1 = _trainer(app, admin, outbox)
    t2, me2 = _trainer(app, admin, outbox)
    eng = make_engagement(app, admin, "workshop")
    admin.post(f"/workshops/{eng.id}/team", data={"m-employee_id": str(t1.id), "m-role": "trainer", "m-section_id": "",
                                                 "m-responsibilities": "", "m-agreed_fee": ""})

    admin.post("/drive/folders", data={"name": "Admin only", "engagement_id": "", "employee_id": ""})
    admin.post("/drive/folders", data={"name": "Workshop materials", "engagement_id": str(eng.id), "employee_id": ""})
    admin.post("/drive/folders", data={"name": "T2 personal", "engagement_id": "", "employee_id": str(t2.id)})
    admin_only, ws, personal = _folder(app, "Admin only"), _folder(app, "Workshop materials"), _folder(app, "T2 personal")

    # uploads of different types; a script is refused
    res = admin.post(f"/drive/folder/{ws}/upload", data={"files": [
        (io.BytesIO(b"%PDF-1.4 slides"), "Day1.pdf"), (io.BytesIO(b"fake mp4 data"), "recording.mp4"),
        (io.BytesIO(b"a,b\n1,2"), "marks.xlsx"), (io.BytesIO(b"echo hi"), "evil.sh")]},
        content_type="multipart/form-data", follow_redirects=True)
    assert b"Uploaded 3 files" in res.data
    assert b"evil.sh: program / script files can" in res.data
    page = admin.get(f"/drive/folder/{ws}").data.decode()
    assert "Day1.pdf" in page and "recording.mp4" in page and "marks.xlsx" in page

    # trainer on the workshop sees it, can upload and make sub-folders; can't see the others
    assert "Workshop materials" in me1.get("/drive/").data.decode()
    mine = me1.get("/drive/").data.decode()
    assert "Admin only" not in mine and "T2 personal" not in mine
    assert me1.get(f"/drive/folder/{admin_only}").status_code == 404
    assert me1.post(f"/drive/folder/{ws}/upload", data={"files": [(io.BytesIO(b"notes"), "notes.txt")]},
                    content_type="multipart/form-data").status_code == 302
    me1.post("/drive/folders", data={"name": "Trainer notes", "parent_id": str(ws)})
    sub = _folder(app, "Trainer notes")
    assert me1.get(f"/drive/folder/{sub}").status_code == 200
    assert me1.post("/drive/folders", data={"name": "Top level"}).status_code == 403

    # download: pdf inline, xlsx as attachment
    with app.app_context():
        files = {f.name: f.id for f in db.session.scalars(select(DriveFile).where(DriveFile.folder_id == ws))}
    r = me1.get(f"/drive/file/{files['Day1.pdf']}")
    assert r.status_code == 200 and r.headers["Content-Type"].startswith("application/pdf")
    r = me1.get(f"/drive/file/{files['marks.xlsx']}")
    assert "attachment" in r.headers["Content-Disposition"]

    # the other trainer only sees their personal folder
    t2_page = me2.get("/drive/").data.decode()
    assert "T2 personal" in t2_page and "Workshop materials" not in t2_page
    assert me2.get(f"/drive/file/{files['Day1.pdf']}").status_code == 404

    # trainer can't delete the shared root, but admin can; deleting hides everything inside
    assert me1.post(f"/drive/folder/{ws}/delete").status_code == 403
    admin.post(f"/drive/folder/{ws}/delete")
    assert me1.get(f"/drive/folder/{sub}").status_code == 404


def test_share_single_file(app, admin, outbox):
    from app.models import DriveFile
    t1, me1 = _trainer(app, admin, outbox)
    admin.post("/drive/folders", data={"name": "Private stuff", "engagement_id": "", "employee_id": ""})
    fid = _folder(app, "Private stuff")
    admin.post(f"/drive/folder/{fid}/upload", data={"files": [(io.BytesIO(b"%PDF-1.4 offer"), "Offer letter.pdf"),
                                                              (io.BytesIO(b"%PDF-1.4 other"), "Other.pdf")]},
               content_type="multipart/form-data")
    with app.app_context():
        files = {f.name: f.id for f in db.session.scalars(select(DriveFile).where(DriveFile.folder_id == fid))}
    assert me1.get(f"/drive/file/{files['Offer letter.pdf']}").status_code == 404
    assert admin.post(f"/drive/file/{files['Offer letter.pdf']}/share",
                      data={"engagement_id": "", "employee_id": str(t1.id)}).status_code == 302
    mine = me1.get("/drive/").data.decode()
    assert "Files shared with you" in mine and "Offer letter.pdf" in mine and "Other.pdf" not in mine
    assert me1.get(f"/drive/file/{files['Offer letter.pdf']}").status_code == 200
    assert me1.get(f"/drive/folder/{fid}").status_code == 404              # the folder itself stays private
    assert me1.post(f"/drive/file/{files['Offer letter.pdf']}/delete").status_code == 403   # view-only
    assert me1.post(f"/drive/file/{files['Offer letter.pdf']}/share", data={"employee_id": ""}).status_code == 403
    page = admin.get(f"/drive/folder/{fid}").data.decode()
    assert "Upload" in page and "New folder" in page and "Save sharing" in page
