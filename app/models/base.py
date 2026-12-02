"""Declarative base, column types and mixins shared by every model.

Conventions (see docs/01-structure-plan.md):
  * uuid PKs, human codes in separate UNIQUE columns
  * money = NUMERIC(14,2) via Mapped[Decimal]; timestamps = timestamptz
  * status columns are text + CHECK (easier to evolve than native enums)
"""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (CheckConstraint, DateTime, ForeignKey, LargeBinary, MetaData, Numeric, Text,
                        func, text)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, registry

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    # Set on the registry (not as class attrs) so Flask-SQLAlchemy can subclass this base.
    registry = registry(
        metadata=MetaData(naming_convention=NAMING),
        type_annotation_map={
            str: Text(),
            Decimal: Numeric(14, 2),
            datetime: DateTime(timezone=True),
            dict: JSONB(),
            list: JSONB(),
            bytes: LargeBinary(),
            uuid.UUID: UUID(as_uuid=True),
        },
    )


# ---------------------------------------------------------------- helpers

def check_in(column: str, *values: str, name: str | None = None) -> CheckConstraint:
    """CHECK (column IN ('a','b',...)). NULL passes, so nullable columns stay optional."""
    allowed = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=name or f"{column}_valid")


def fk(target: str, **kw):
    """Shorthand for a foreign-key column."""
    return mapped_column(ForeignKey(target), **kw)


def user_fk(**kw):
    return mapped_column(ForeignKey("users.id"), **kw)


def money(precision: int = 14, scale: int = 2, **kw):
    return mapped_column(Numeric(precision, scale), **kw)


# ---------------------------------------------------------------- mixins

class UUIDPk:
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))


class CreatedAt:
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Timestamps(CreatedAt):
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class CreatedBy:
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class AuditCols(CreatedBy):
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class SoftDelete:
    deleted_at: Mapped[datetime | None]


class Audited(UUIDPk, Timestamps, AuditCols):
    """id + created/updated at/by — the standard business-record shape."""


# Re-exported so model modules have one import line
__all__ = ["Base", "Mapped", "mapped_column", "check_in", "fk", "user_fk", "money", "UUIDPk", "CreatedAt",
           "Timestamps", "CreatedBy", "AuditCols", "SoftDelete", "Audited", "CheckConstraint", "text", "func"]
