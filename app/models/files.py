from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Index, text

from app.models.base import Base, CreatedAt, CreatedBy, Mapped, SoftDelete, UUIDPk, check_in, fk, mapped_column, user_fk


class File(UUIDPk, SoftDelete, Base):
    """Metadata for an object in private storage (R2/S3). Never a public URL."""
    __tablename__ = "files"

    storage_key: Mapped[str] = mapped_column(unique=True)
    original_name: Mapped[str]
    mime_type: Mapped[str]
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str]
    sensitivity: Mapped[str] = mapped_column(server_default="internal")   # restricted = identity documents
    uploaded_by: Mapped[uuid.UUID | None] = user_fk()
    uploaded_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (check_in("sensitivity", "internal", "confidential", "restricted"),)


class FileLink(UUIDPk, CreatedAt, CreatedBy, SoftDelete, Base):
    """Attach a file to any record: (entity_type, entity_id, category)."""
    __tablename__ = "file_links"

    file_id: Mapped[uuid.UUID] = fk("files.id")
    entity_type: Mapped[str]       # 'engagement','client','employee','invoice','bill','expense','receipt',...
    entity_id: Mapped[uuid.UUID]
    category: Mapped[str]          # 'agreement','payment_proof','certificate','aadhaar_front','pan','resume',...
    note: Mapped[str | None]

    __table_args__ = (
        Index("ix_file_links_entity", "entity_type", "entity_id", postgresql_where=text("deleted_at IS NULL")),
    )
