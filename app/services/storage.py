"""Private file storage (PRD §21.2, §24.2).

STORAGE_BACKEND:
  local → files under STORAGE_LOCAL_DIR (development); served through the authenticated /files route
  s3    → S3-compatible bucket (AWS S3 / Cloudflare R2); short-lived presigned URLs, bucket stays private

The file type is decided by the bytes, not by the uploaded name or browser-supplied content type.
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import current_app, url_for
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

from app.extensions import db
from app.models import File

IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp"}
DOCUMENT_TYPES = IMAGE_TYPES | {"application/pdf"}
EXTENSIONS = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "application/pdf": ".pdf"}


class StorageError(ValueError):
    pass


def sniff_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    return None


# ------------------------------------------------------------------ backends

class LocalBackend:
    def __init__(self, root: str):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if self.root.resolve() not in path.parents:
            raise StorageError("Invalid storage key")
        return path

    def put(self, key: str, data: bytes, mime: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def url(self, file: File) -> str:
        return url_for("files.download", file_id=file.id)


class S3Backend:
    def __init__(self, cfg):
        import boto3
        self.bucket = cfg["S3_BUCKET"]
        self.client = boto3.client("s3", endpoint_url=cfg.get("S3_ENDPOINT_URL") or None,
                                   aws_access_key_id=cfg.get("S3_ACCESS_KEY_ID"),
                                   aws_secret_access_key=cfg.get("S3_SECRET_ACCESS_KEY"),
                                   region_name=cfg.get("S3_REGION") or "auto")

    def put(self, key: str, data: bytes, mime: str) -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=mime)

    def get(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def url(self, file: File) -> str:
        return self.client.generate_presigned_url(
            "get_object", ExpiresIn=300,
            Params={"Bucket": self.bucket, "Key": file.storage_key,
                    "ResponseContentDisposition": f'inline; filename="{secure_filename(file.original_name)}"'})


def backend():
    cfg = current_app.config
    if cfg.get("STORAGE_BACKEND") == "s3":
        return S3Backend(cfg)
    return LocalBackend(cfg["STORAGE_LOCAL_DIR"])


# ------------------------------------------------------------------ API

def save_upload(upload: FileStorage, *, allowed: set[str], max_bytes: int = 5 * 1024 * 1024,
                sensitivity: str = "internal", folder: str = "misc", actor=None) -> File:
    if upload is None or not upload.filename:
        raise StorageError("No file selected.")
    data = upload.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise StorageError(f"File is too large (max {max_bytes // (1024 * 1024)} MB).")
    if not data:
        raise StorageError("The file is empty.")
    mime = sniff_mime(data)
    if mime not in allowed:
        kinds = ", ".join(sorted(EXTENSIONS[m].lstrip(".").upper() for m in allowed))
        raise StorageError(f"Unsupported file type. Allowed: {kinds}.")

    now = datetime.now(timezone.utc)
    key = f"{folder}/{now:%Y/%m}/{uuid.uuid4().hex}{EXTENSIONS[mime]}"
    backend().put(key, data, mime)
    f = File(storage_key=key, original_name=secure_filename(upload.filename)[:200] or f"upload{EXTENSIONS[mime]}",
             mime_type=mime, size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
             sensitivity=sensitivity, uploaded_by=getattr(actor, "id", None))
    db.session.add(f)
    db.session.flush()
    return f


def file_url(file: File | None) -> str | None:
    return backend().url(file) if file is not None else None


def read_bytes(file: File) -> bytes:
    return backend().get(file.storage_key)


def save_bytes(data: bytes, *, name: str, mime: str, folder: str = "misc", sensitivity: str = "internal",
               actor=None) -> File:
    """Store bytes the portal generated itself (previews, rendered PDFs)."""
    now = datetime.now(timezone.utc)
    key = f"{folder}/{now:%Y/%m}/{uuid.uuid4().hex}{EXTENSIONS.get(mime, '')}"
    backend().put(key, data, mime)
    f = File(storage_key=key, original_name=name[:200], mime_type=mime, size_bytes=len(data),
             sha256=hashlib.sha256(data).hexdigest(), sensitivity=sensitivity, uploaded_by=getattr(actor, "id", None))
    db.session.add(f)
    db.session.flush()
    return f
