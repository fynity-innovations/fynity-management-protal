"""Fynity Drive pages (admins: everything; trainers / employees: folders shared with them)."""
from __future__ import annotations

import io
import uuid

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from sqlalchemy import select

from app.blueprints.auth.forms import EmptyForm
from app.extensions import db
from app.models import DriveFile, DriveFolder, Employee, Engagement, File, User
from app.services import drive as svc
from app.services.storage import S3Backend, backend, read_bytes
from app.utils.params import as_uuid

bp = Blueprint("drive", __name__, url_prefix="/drive")
ENG_EP = {"project": "projects", "workshop": "workshops", "program": "programs", "event": "events"}


def _check():
    if not EmptyForm().validate_on_submit():
        abort(400)


def _folder(folder_id) -> DriveFolder:
    f = db.session.get(DriveFolder, folder_id)
    if not svc.can_access(f, current_user):
        abort(404)
    return f


def _is_admin() -> bool:
    return current_user.role == "admin"


def _choices():
    engs = db.session.scalars(select(Engagement).where(Engagement.deleted_at.is_(None))
                              .order_by(Engagement.type, Engagement.start_date.desc().nullslast())).all()
    people = db.session.scalars(select(Employee).where(Employee.deleted_at.is_(None))
                                .order_by(Employee.full_name)).all()
    return engs, people


@bp.get("/")
def index():
    eng_id, emp_id = as_uuid(request.args.get("engagement")), as_uuid(request.args.get("employee"))
    roots = svc.roots_for(current_user)
    if eng_id:
        roots = [f for f in roots if f.engagement_id == eng_id]
    if emp_id:
        roots = [f for f in roots if f.employee_id == emp_id]
    st = svc.stats([f.id for f in roots])
    engs, people = _choices() if _is_admin() else ([], [])
    eng_map = {e.id: e for e in engs}
    emp_map = {p.id: p for p in people}
    groups = []
    if _is_admin() and not (eng_id or emp_id):
        groups = [("Fynity drive (admins only)", [f for f in roots if not f.engagement_id and not f.employee_id]),
                  ("Projects, workshops, programs & events", [f for f in roots if f.engagement_id]),
                  ("Trainers & employees", [f for f in roots if f.employee_id and not f.engagement_id])]
    else:
        groups = [("Shared with you" if not _is_admin() else "Folders", roots)]
    shared_files = [] if _is_admin() else svc.shared_files_for(current_user)
    return render_template("drive/index.html", groups=groups, st=st, eng_map=eng_map, emp_map=emp_map,
                           shared_files=shared_files, kind=svc.kind,
                           engs=engs, people=people, eng_id=eng_id, emp_id=emp_id, empty=EmptyForm(),
                           eng_ep=ENG_EP, human=svc.human_size,
                           filter_eng=eng_map.get(eng_id), filter_emp=emp_map.get(emp_id))


@bp.post("/folders")
def create():
    _check()
    parent = _folder(as_uuid(request.form.get("parent_id"))) if request.form.get("parent_id") else None
    if parent is None and not _is_admin():
        abort(403)
    try:
        f = svc.create_folder(request.form.get("name", ""), parent, current_user,
                              engagement_id=as_uuid(request.form.get("engagement_id")),
                              employee_id=as_uuid(request.form.get("employee_id")),
                              description=request.form.get("description"))
    except svc.DriveError as exc:
        db.session.rollback()
        flash(str(exc), "error")
        return redirect(request.referrer or url_for("drive.index"))
    db.session.commit()
    flash(f"Folder “{f.name}” created.", "success")
    return redirect(url_for("drive.folder", folder_id=f.id))


@bp.get("/folder/<uuid:folder_id>")
def folder(folder_id: uuid.UUID):
    f = _folder(folder_id)
    path = svc.chain(f)
    subs = svc.children(f)
    files = svc.files_in(f)
    root = path[0]
    eng = db.session.get(Engagement, f.engagement_id) if f.engagement_id else None
    emp = db.session.get(Employee, f.employee_id) if f.employee_id else None
    inherited_eng = next((db.session.get(Engagement, p.engagement_id) for p in reversed(path) if p.engagement_id), None)
    inherited_emp = next((db.session.get(Employee, p.employee_id) for p in reversed(path) if p.employee_id), None)
    engs, people = _choices() if _is_admin() else ([], [])
    uploaders = dict(db.session.execute(select(User.id, User.full_name)).all())
    eng_names = {e.id: e.code for e in engs}
    emp_names = {p.id: p.full_name for p in people}
    return render_template("drive/folder.html", f=f, path=path, subs=subs, files=files, eng=eng, emp=emp,
                           inherited_eng=inherited_eng, inherited_emp=inherited_emp, engs=engs, people=people,
                           st=svc.stats([s.id for s in subs]), uploaders=uploaders, kind=svc.kind,
                           human=svc.human_size, max_mb=svc.max_bytes() // (1024 * 1024), empty=EmptyForm(),
                           eng_ep=ENG_EP, is_root=root.id == f.id, eng_names=eng_names, emp_names=emp_names)


@bp.post("/folder/<uuid:folder_id>/upload")
def upload(folder_id: uuid.UUID):
    _check()
    f = _folder(folder_id)
    done, errors = 0, []
    for up in request.files.getlist("files"):
        if not getattr(up, "filename", ""):
            continue
        try:
            svc.upload(f, up, current_user)
            done += 1
        except svc.DriveError as exc:
            errors.append(str(exc))
    db.session.commit()
    if done:
        flash(f"Uploaded {done} file{'s' if done != 1 else ''}.", "success")
    for e in errors:
        flash(e, "error")
    if not done and not errors:
        flash("Choose one or more files to upload.", "error")
    return redirect(url_for("drive.folder", folder_id=f.id))


@bp.post("/folder/<uuid:folder_id>/rename")
def rename(folder_id: uuid.UUID):
    _check()
    f = _folder(folder_id)
    try:
        svc.rename_folder(f, request.form.get("name", ""), current_user)
    except svc.DriveError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        db.session.commit()
    return redirect(url_for("drive.folder", folder_id=f.id))


@bp.post("/folder/<uuid:folder_id>/assign")
def assign(folder_id: uuid.UUID):
    _check()
    if not _is_admin():
        abort(403)
    f = _folder(folder_id)
    svc.assign(f, as_uuid(request.form.get("engagement_id")), as_uuid(request.form.get("employee_id")), current_user)
    db.session.commit()
    flash("Sharing updated.", "success")
    return redirect(url_for("drive.folder", folder_id=f.id))


@bp.post("/folder/<uuid:folder_id>/delete")
def delete(folder_id: uuid.UUID):
    _check()
    f = _folder(folder_id)
    if not _is_admin() and svc.chain(f)[0].id == f.id:
        abort(403)                                   # trainers can't delete a folder that was shared with them
    parent = f.parent_id
    svc.delete_folder(f, current_user)
    db.session.commit()
    flash(f"Deleted “{f.name}”.", "success")
    return redirect(url_for("drive.folder", folder_id=parent) if parent and svc.can_access(db.session.get(DriveFolder, parent), current_user)
                    else url_for("drive.index"))


def _file(file_id, edit: bool = False) -> DriveFile:
    df = db.session.get(DriveFile, file_id)
    if not svc.can_access_file(df, current_user):
        abort(404)
    if edit and not svc.can_edit_file(df, current_user):
        abort(403)
    return df


@bp.post("/file/<uuid:file_id>/share")
def share_file(file_id: uuid.UUID):
    _check()
    if not _is_admin():
        abort(403)
    df = _file(file_id)
    svc.share_file(df, as_uuid(request.form.get("engagement_id")), as_uuid(request.form.get("employee_id")), current_user)
    db.session.commit()
    flash(f"Sharing updated for “{df.name}”.", "success")
    return redirect(url_for("drive.folder", folder_id=df.folder_id))


@bp.get("/file/<uuid:file_id>")
def download(file_id: uuid.UUID):
    df = _file(file_id)
    fobj = db.session.get(File, df.file_id)
    store = backend()
    if isinstance(store, S3Backend):
        return redirect(store.url(fobj))
    inline = df.mime_type in svc.INLINE_TYPES and not request.args.get("download")
    resp = send_file(io.BytesIO(read_bytes(fobj)), mimetype=df.mime_type if inline else "application/octet-stream",
                     download_name=df.name, as_attachment=not inline, max_age=0, conditional=True)
    resp.headers["Cache-Control"] = "private, no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@bp.post("/file/<uuid:file_id>/rename")
def rename_file(file_id: uuid.UUID):
    _check()
    df = _file(file_id, edit=True)
    try:
        svc.rename_file(df, request.form.get("name", ""), current_user)
    except svc.DriveError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        db.session.commit()
    return redirect(url_for("drive.folder", folder_id=df.folder_id))


@bp.post("/file/<uuid:file_id>/delete")
def delete_file(file_id: uuid.UUID):
    _check()
    df = _file(file_id, edit=True)
    svc.delete_file(df, current_user)
    db.session.commit()
    flash(f"Deleted “{df.name}”.", "success")
    return redirect(url_for("drive.folder", folder_id=df.folder_id))
