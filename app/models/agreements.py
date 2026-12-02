"""One agreement per project / workshop / program / event (with the client) and per employee or trainer.

Admins keep it up to date. Every change is audit-logged against the parent record, and every uploaded copy
stays linked (file_links, category 'agreement'), so older versions are never lost.
"""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import CheckConstraint, UniqueConstraint

from app.models.base import Audited, Base, Mapped, check_in, fk, mapped_column, money

AGREEMENT_ENTITIES = ("engagement", "employee")
AGREEMENT_STATUSES = ("draft", "sent", "signed", "expired", "terminated")


class Agreement(Audited, Base):
    __tablename__ = "agreements"

    entity_type: Mapped[str]
    entity_id: Mapped[uuid.UUID]
    agreement_no: Mapped[str | None]
    title: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="draft")
    signed_on: Mapped[date | None]
    valid_from: Mapped[date | None]
    valid_until: Mapped[date | None]
    amount: Mapped[Decimal | None] = money()
    payment_terms: Mapped[str | None]
    terms: Mapped[str | None]            # scope / key terms (visible to the trainer for their own agreement)
    notes: Mapped[str | None]            # internal, admins only
    file_id: Mapped[uuid.UUID | None] = fk("files.id")   # current signed copy

    __table_args__ = (
        UniqueConstraint("entity_type", "entity_id", name="uq_agreements_entity"),
        check_in("entity_type", *AGREEMENT_ENTITIES),
        check_in("status", *AGREEMENT_STATUSES),
        CheckConstraint("amount IS NULL OR amount >= 0", name="amount_non_negative"),
        CheckConstraint("valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from", name="date_order"),
    )
