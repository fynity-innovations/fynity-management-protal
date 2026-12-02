"""Fynity Drive: folders of any files, assigned to a project / workshop / program / event, a trainer, or admins only.

Access: admins see everything. A trainer / employee sees a folder (and its sub-folders) when it is assigned to them,
or to an engagement they are on the team of; they can upload, rename and delete files inside it.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Index, text

from app.models.base import Base, CreatedAt, CreatedBy, Mapped, UUIDPk, fk, mapped_column, user_fk


class DriveFolder(UUIDPk, CreatedAt, CreatedBy, Base):
    __tablename__ = "drive_folders"

    name: Mapped[str]
    parent_id: Mapped[uuid.UUID | None] = fk("drive_folders.id", index=True)
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id", index=True)   # shared with that team
    employee_id: Mapped[uuid.UUID | None] = fk("employees.id", index=True)       # shared with that person
    description: Mapped[str | None]
    deleted_at: Mapped[datetime | None]


class DriveFile(UUIDPk, Base):
    __tablename__ = "drive_files"

    folder_id: Mapped[uuid.UUID] = fk("drive_folders.id")
    file_id: Mapped[uuid.UUID] = fk("files.id")
    name: Mapped[str]
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    mime_type: Mapped[str]
    uploaded_by: Mapped[uuid.UUID | None] = user_fk()
    uploaded_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    deleted_at: Mapped[datetime | None]
    # a single file can also be shared on its own (like "Share" on one file in Google Drive)
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id")
    employee_id: Mapped[uuid.UUID | None] = fk("employees.id")

    __table_args__ = (Index("ix_drive_files_folder", "folder_id", postgresql_where=text("deleted_at IS NULL")),
                      Index("ix_drive_files_shared_emp", "employee_id", postgresql_where=text("deleted_at IS NULL")),
                      Index("ix_drive_files_shared_eng", "engagement_id", postgresql_where=text("deleted_at IS NULL")))
