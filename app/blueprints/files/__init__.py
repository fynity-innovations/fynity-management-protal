"""Authenticated file delivery. Files are never publicly reachable."""
from __future__ import annotations

import io
import uuid

from flask import Blueprint, abort, redirect, send_file
from flask_login import current_user

from app.extensions import db
from app.models import File
from app.services import audit
from app.services.storage import S3Backend, backend, read_bytes

bp = Blueprint("files", __name__, url_prefix="/files")


def can_view(file: File) -> bool:
    """Admins see everything; an employee sees only files attached to their own employee record or payslips."""
    if not current_user.is_authenticated:
        return False
    if current_user.role == "admin":
        return True
    from sqlalchemy import select
    from app.models import FileLink, Payslip
    from app.services.people import employee_for_user
    emp = employee_for_user(current_user)
    if emp is None:
        return False
    linked = db.session.scalar(select(FileLink.id).where(FileLink.file_id == file.id, FileLink.entity_type == "employee",
                                                         FileLink.entity_id == emp.id, FileLink.deleted_at.is_(None)))
    if linked:
        return True
    return bool(db.session.scalar(select(Payslip.id).where(Payslip.pdf_file_id == file.id, Payslip.employee_id == emp.id,
                                                           Payslip.status.in_(("published", "paid")))))


@bp.get("/<uuid:file_id>")
def download(file_id: uuid.UUID):
    file = db.session.get(File, file_id)
    if file is None or file.deleted_at is not None:
        abort(404)
    if not can_view(file):
        abort(403)
    if file.sensitivity == "restricted":
        audit.record("download", "file", file.id, module="files")
        db.session.commit()
    store = backend()
    if isinstance(store, S3Backend):
        return redirect(store.url(file))
    resp = send_file(io.BytesIO(read_bytes(file)), mimetype=file.mime_type, download_name=file.original_name,
                     as_attachment=False, max_age=0)
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


def _image_response(file: File):
    store = backend()
    if isinstance(store, S3Backend):
        return redirect(store.url(file))
    resp = send_file(io.BytesIO(read_bytes(file)), mimetype=file.mime_type, max_age=0)
    resp.headers["Cache-Control"] = "private, max-age=300"
    return resp


@bp.get("/photo/me")
def my_photo():
    """The signed-in user's profile picture (DP)."""
    from app.services.people import photo_file_id_for_user
    fid = photo_file_id_for_user(current_user)
    file = db.session.get(File, fid) if fid else None
    if file is None or file.deleted_at is not None:
        abort(404)
    return _image_response(file)


@bp.get("/photo/employee/<uuid:emp_id>")
def employee_photo(emp_id: uuid.UUID):
    """An employee's DP: admins see anyone's, an employee only their own."""
    from app.models import Employee
    emp = db.session.get(Employee, emp_id)
    if emp is None or not emp.photo_file_id or not current_user.is_authenticated:
        abort(404)
    if current_user.role != "admin" and emp.user_id != current_user.id:
        abort(403)
    file = db.session.get(File, emp.photo_file_id)
    if file is None or file.deleted_at is not None:
        abort(404)
    return _image_response(file)
