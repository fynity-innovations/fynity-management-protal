"""Fynity Drive: shared folders for any kind of file.

* Admins see and manage every folder.
* A folder (and everything inside it) can be assigned to a project / workshop / program / event — its team can then
  open it, upload, rename and delete files — and/or to one trainer / employee.
* Unassigned folders are the admins' own drive.
"""
from __future__ import annotations

import hashlib
import mimetypes
import uuid
from datetime import datetime, timezone

from flask import current_app
from sqlalchemy import select
from werkzeug.utils import secure_filename

from app.extensions import db
from app.models import DriveFile, DriveFolder, Employee, Engagement, EngagementMember, File
from app.services import audit
from app.services.storage import backend

# Shown inline in the browser; everything else downloads (so an uploaded .html/.svg can never run in the portal)
INLINE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif", "application/pdf", "video/mp4", "video/webm",
                "audio/mpeg", "audio/mp4", "text/plain"}
BLOCKED_EXT = {".exe", ".bat", ".cmd", ".com", ".msi", ".scr", ".ps1", ".vbs", ".js", ".jar", ".sh"}


class DriveError(ValueError):
    pass


def max_bytes() -> int:
    return int(current_app.config.get("DRIVE_MAX_MB", 200)) * 1024 * 1024


# ------------------------------------------------------------------ access

def _employee(user) -> Employee | None:
    from app.services.people import employee_for_user
    return employee_for_user(user)


def chain(folder: DriveFolder) -> list[DriveFolder]:
    """The folder and its parents, root first."""
    out, seen, f = [], set(), folder
    while f is not None and f.id not in seen:
        seen.add(f.id)
        out.append(f)
        f = db.session.get(DriveFolder, f.parent_id) if f.parent_id else None
    return list(reversed(out))


def _my_engagements(emp: Employee) -> set:
    return set(db.session.scalars(select(EngagementMember.engagement_id).where(
        EngagementMember.employee_id == emp.id, EngagementMember.removed_at.is_(None))))


def can_access(folder: DriveFolder | None, user) -> bool:
    if folder is None or folder.deleted_at is not None or not user.is_authenticated:
        return False
    if user.role == "admin":
        return True
    emp = _employee(user)
    if emp is None:
        return False
    engs = _my_engagements(emp)
    return any(f.employee_id == emp.id or (f.engagement_id and f.engagement_id in engs) for f in chain(folder))


def can_access_file(df: DriveFile | None, user) -> bool:
    """Through its folder, or because the file itself was shared with this person / their team."""
    if df is None or df.deleted_at is not None or not user.is_authenticated:
        return False
    if can_access(db.session.get(DriveFolder, df.folder_id), user):
        return True
    emp = _employee(user)
    if emp is None:
        return False
    return df.employee_id == emp.id or (df.engagement_id is not None and df.engagement_id in _my_engagements(emp))


def can_edit_file(df: DriveFile, user) -> bool:
    """Rename / delete: admins, or anyone who can open the folder (a file shared on its own is view-only)."""
    return user.role == "admin" or can_access(db.session.get(DriveFolder, df.folder_id), user)


def shared_files_for(user) -> list[DriveFile]:
    """Files shared on their own with this person (not through a folder they can already open)."""
    emp = _employee(user)
    if emp is None:
        return []
    engs = _my_engagements(emp)
    cond = DriveFile.employee_id == emp.id
    if engs:
        cond = cond | DriveFile.engagement_id.in_(engs)
    rows = db.session.scalars(select(DriveFile).where(DriveFile.deleted_at.is_(None), cond)
                              .order_by(DriveFile.uploaded_at.desc())).all()
    return [f for f in rows if not can_access(db.session.get(DriveFolder, f.folder_id), user)]


def share_file(f: DriveFile, engagement_id, employee_id, actor) -> None:
    old = {"engagement_id": str(f.engagement_id or ""), "employee_id": str(f.employee_id or "")}
    f.engagement_id, f.employee_id = engagement_id or None, employee_id or None
    audit.record("share_file", "drive_file", f.id, module="drive", actor=actor, old=old,
                 new={"engagement_id": str(engagement_id or ""), "employee_id": str(employee_id or "")})


def roots_for(user) -> list[DriveFolder]:
    """Top folders this person can open."""
    live = DriveFolder.deleted_at.is_(None)
    if user.role == "admin":
        return db.session.scalars(select(DriveFolder).where(live, DriveFolder.parent_id.is_(None))
                                  .order_by(DriveFolder.name)).all()
    emp = _employee(user)
    if emp is None:
        return []
    engs = _my_engagements(emp)
    cond = DriveFolder.employee_id == emp.id
    if engs:
        cond = cond | DriveFolder.engagement_id.in_(engs)
    shared = db.session.scalars(select(DriveFolder).where(live, cond).order_by(DriveFolder.name)).all()
    ids = {f.id for f in shared}
    # don't list a folder separately when its parent is already shared
    return [f for f in shared if not any(p.id in ids for p in chain(f)[:-1])]


def children(folder: DriveFolder | None) -> list[DriveFolder]:
    parent = DriveFolder.parent_id.is_(None) if folder is None else DriveFolder.parent_id == folder.id
    return db.session.scalars(select(DriveFolder).where(parent, DriveFolder.deleted_at.is_(None))
                              .order_by(DriveFolder.name)).all()


def files_in(folder: DriveFolder) -> list[DriveFile]:
    return db.session.scalars(select(DriveFile).where(DriveFile.folder_id == folder.id, DriveFile.deleted_at.is_(None))
                              .order_by(DriveFile.uploaded_at.desc())).all()


def stats(folder_ids: list) -> dict:
    """{folder_id: (file count, bytes)} for direct contents."""
    from sqlalchemy import func
    if not folder_ids:
        return {}
    rows = db.session.execute(select(DriveFile.folder_id, func.count(), func.coalesce(func.sum(DriveFile.size_bytes), 0))
                              .where(DriveFile.folder_id.in_(folder_ids), DriveFile.deleted_at.is_(None))
                              .group_by(DriveFile.folder_id)).all()
    return {fid: (n, size) for fid, n, size in rows}


# ------------------------------------------------------------------ changes

def create_folder(name: str, parent: DriveFolder | None, actor, engagement_id=None, employee_id=None,
                  description: str | None = None) -> DriveFolder:
    name = (name or "").strip()[:120]
    if not name:
        raise DriveError("Give the folder a name.")
    if engagement_id and db.session.get(Engagement, engagement_id) is None:
        raise DriveError("That project / workshop no longer exists.")
    if employee_id and db.session.get(Employee, employee_id) is None:
        raise DriveError("That person no longer exists.")
    f = DriveFolder(name=name, parent_id=parent.id if parent else None, created_by=actor.id,
                    engagement_id=engagement_id if actor.role == "admin" else None,
                    employee_id=employee_id if actor.role == "admin" else None,
                    description=(description or "").strip()[:300] or None)
    db.session.add(f)
    db.session.flush()
    audit.record("create_folder", "drive_folder", f.id, module="drive", actor=actor, new={"name": name})
    return f


def assign(folder: DriveFolder, engagement_id, employee_id, actor) -> None:
    old = {"engagement_id": str(folder.engagement_id or ""), "employee_id": str(folder.employee_id or "")}
    folder.engagement_id, folder.employee_id = engagement_id or None, employee_id or None
    audit.record("assign_folder", "drive_folder", folder.id, module="drive", actor=actor, old=old,
                 new={"engagement_id": str(engagement_id or ""), "employee_id": str(employee_id or "")})


def rename_folder(folder: DriveFolder, name: str, actor) -> None:
    name = (name or "").strip()[:120]
    if not name:
        raise DriveError("Give the folder a name.")
    folder.name = name
    audit.record("rename_folder", "drive_folder", folder.id, module="drive", actor=actor, new={"name": name})


def delete_folder(folder: DriveFolder, actor) -> None:
    now = datetime.now(timezone.utc)
    todo = [folder]
    while todo:
        f = todo.pop()
        f.deleted_at = now
        for ff in files_in(f):
            ff.deleted_at = now
        todo.extend(children(f))
    audit.record("delete_folder", "drive_folder", folder.id, module="drive", actor=actor, old={"name": folder.name})


def upload(folder: DriveFolder, up, actor) -> DriveFile:
    if up is None or not getattr(up, "filename", ""):
        raise DriveError("Choose a file.")
    name = secure_filename(up.filename)[:200] or "file"
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    if ext in BLOCKED_EXT:
        raise DriveError(f"{name}: program / script files can't be stored in the drive.")
    limit = max_bytes()
    data = up.read(limit + 1)
    if len(data) > limit:
        raise DriveError(f"{name} is larger than {limit // (1024 * 1024)} MB.")
    if not data:
        raise DriveError(f"{name} is empty.")
    mime = up.mimetype if up.mimetype and up.mimetype != "application/octet-stream" else None
    mime = mime or mimetypes.guess_type(name)[0] or "application/octet-stream"
    now = datetime.now(timezone.utc)
    key = f"drive/{now:%Y/%m}/{uuid.uuid4().hex}{ext}"
    backend().put(key, data, mime)
    fobj = File(storage_key=key, original_name=name, mime_type=mime, size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(), sensitivity="internal", uploaded_by=actor.id)
    db.session.add(fobj)
    db.session.flush()
    df = DriveFile(folder_id=folder.id, file_id=fobj.id, name=up.filename[:200] or name, size_bytes=len(data),
                   mime_type=mime, uploaded_by=actor.id)
    db.session.add(df)
    db.session.flush()
    audit.record("upload", "drive_file", df.id, module="drive", actor=actor,
                 new={"name": df.name, "folder": folder.name, "size": len(data)})
    return df


def rename_file(f: DriveFile, name: str, actor) -> None:
    name = (name or "").strip()[:200]
    if not name:
        raise DriveError("Give the file a name.")
    f.name = name
    audit.record("rename_file", "drive_file", f.id, module="drive", actor=actor, new={"name": name})


def delete_file(f: DriveFile, actor) -> None:
    f.deleted_at = datetime.now(timezone.utc)
    audit.record("delete_file", "drive_file", f.id, module="drive", actor=actor, old={"name": f.name})


def kind(mime: str) -> str:
    """Icon group for a file."""
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("video/"):
        return "video"
    if mime.startswith("audio/"):
        return "audio"
    if mime == "application/pdf":
        return "pdf"
    if "spreadsheet" in mime or "excel" in mime or mime == "text/csv":
        return "sheet"
    if "presentation" in mime or "powerpoint" in mime:
        return "slides"
    if "word" in mime or "document" in mime or mime.startswith("text/"):
        return "doc"
    if "zip" in mime or "compressed" in mime:
        return "zip"
    return "file"


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"
