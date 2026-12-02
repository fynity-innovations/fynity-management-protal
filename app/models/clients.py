from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import CHAR, Index, false, text, true
from sqlalchemy.orm import relationship

from app.models.base import (Audited, Base, CreatedAt, CreatedBy, Mapped, SoftDelete, UUIDPk, check_in, fk,
                             mapped_column)


class Client(Audited, SoftDelete, Base):
    __tablename__ = "clients"

    client_code: Mapped[str] = mapped_column(unique=True)     # CLT0001
    name: Mapped[str]
    normalized_name: Mapped[str]                              # lower-case, no punctuation (dedupe)
    org_type: Mapped[str]
    website: Mapped[str | None]
    email: Mapped[str | None]
    phone: Mapped[str | None]
    alt_phone: Mapped[str | None]
    address_line1: Mapped[str | None]
    address_line2: Mapped[str | None]
    city: Mapped[str | None]
    state: Mapped[str | None]
    state_code: Mapped[str | None] = mapped_column(CHAR(2))
    pincode: Mapped[str | None]
    country: Mapped[str] = mapped_column(server_default="India")
    gstin: Mapped[str | None]
    pan: Mapped[str | None]
    notes: Mapped[str | None]
    is_active: Mapped[bool] = mapped_column(server_default=true())

    contacts: Mapped[list["ClientContact"]] = relationship(back_populates="client")

    __table_args__ = (
        check_in("org_type", "college", "university", "company", "government", "ngo", "individual", "other"),
        Index("ux_clients_gstin", "gstin", unique=True,
              postgresql_where=text("gstin IS NOT NULL AND deleted_at IS NULL")),
        Index("ix_clients_name_trgm", "normalized_name", postgresql_using="gin",
              postgresql_ops={"normalized_name": "gin_trgm_ops"}),
    )


class ClientContact(Audited, SoftDelete, Base):
    __tablename__ = "client_contacts"

    client_id: Mapped[uuid.UUID] = fk("clients.id", index=True)
    name: Mapped[str]
    designation: Mapped[str | None]
    contact_role: Mapped[str] = mapped_column(server_default="other")
    email: Mapped[str | None]
    phone: Mapped[str | None]
    alt_phone: Mapped[str | None]
    is_primary: Mapped[bool] = mapped_column(server_default=false())
    notes: Mapped[str | None]

    client: Mapped[Client] = relationship(back_populates="contacts")

    __table_args__ = (
        check_in("contact_role", "principal", "placement_officer", "coordinator", "hod", "accounts",
                 "director", "other"),
    )


class ClientInteraction(UUIDPk, CreatedAt, CreatedBy, Base):
    __tablename__ = "client_interactions"

    client_id: Mapped[uuid.UUID] = fk("clients.id")
    engagement_id: Mapped[uuid.UUID | None] = fk("engagements.id")
    contact_id: Mapped[uuid.UUID | None] = fk("client_contacts.id")
    kind: Mapped[str]
    occurred_at: Mapped[datetime]
    summary: Mapped[str]
    next_follow_up: Mapped[date | None]

    __table_args__ = (check_in("kind", "call", "meeting", "email", "visit", "other"),)


class Vendor(Audited, SoftDelete, Base):
    __tablename__ = "vendors"

    name: Mapped[str]
    normalized_name: Mapped[str]
    email: Mapped[str | None]
    phone: Mapped[str | None]
    address: Mapped[str | None]
    gstin: Mapped[str | None]
    pan: Mapped[str | None]
    notes: Mapped[str | None]
    is_active: Mapped[bool] = mapped_column(server_default=true())

    __table_args__ = (
        Index("ux_vendors_gstin", "gstin", unique=True,
              postgresql_where=text("gstin IS NOT NULL AND deleted_at IS NULL")),
    )
