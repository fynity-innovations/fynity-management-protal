from __future__ import annotations

import uuid
from datetime import datetime

from flask_login import UserMixin
from sqlalchemy import BigInteger, Index, false, text
from sqlalchemy.dialects.postgresql import CITEXT, INET

from app.models.base import Audited, Base, CreatedAt, Mapped, UUIDPk, check_in, fk, mapped_column, user_fk


class User(UserMixin, Audited, Base):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(CITEXT, unique=True)
    password_hash: Mapped[str | None]                      # argon2; NULL until setup link used
    role: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="pending_setup")
    full_name: Mapped[str]
    phone: Mapped[str | None]
    avatar_file_id: Mapped[uuid.UUID | None] = fk("files.id")       # DP for users without an employee record
    designation: Mapped[str | None]                                 # admin profile: "Co-founder & CEO"
    linkedin_url: Mapped[str | None]
    github_url: Mapped[str | None]
    bio: Mapped[str | None]
    must_change_password: Mapped[bool] = mapped_column(server_default=false())
    totp_secret_enc: Mapped[bytes | None]
    failed_login_count: Mapped[int] = mapped_column(server_default="0")
    locked_until: Mapped[datetime | None]
    last_login_at: Mapped[datetime | None]

    __table_args__ = (
        check_in("role", "admin", "employee"),
        check_in("status", "pending_setup", "active", "suspended", "deactivated"),
    )

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def is_active(self) -> bool:            # Flask-Login
        return self.status == "active"

    @property
    def initials(self) -> str:
        parts = self.full_name.split()
        return "".join(p[0] for p in parts[:2]).upper() or "?"

    def __repr__(self) -> str:
        return f"<User {self.email} {self.role}>"


class UserSession(UUIDPk, Base):
    __tablename__ = "user_sessions"

    user_id: Mapped[uuid.UUID] = user_fk()
    session_hash: Mapped[str] = mapped_column(unique=True)
    ip: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    last_seen_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]

    __table_args__ = (
        Index("ix_user_sessions_user", "user_id", postgresql_where=text("revoked_at IS NULL")),
    )


class LoginHistory(Base):
    __tablename__ = "login_history"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[uuid.UUID | None] = user_fk()
    email_attempted: Mapped[str] = mapped_column(CITEXT)
    success: Mapped[bool]
    failure_reason: Mapped[str | None]
    ip: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None]
    occurred_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class AuthToken(UUIDPk, CreatedAt, Base):
    """OTPs, password-setup links, reset links. Only the hash is stored."""
    __tablename__ = "auth_tokens"

    user_id: Mapped[uuid.UUID | None] = user_fk()
    email: Mapped[str] = mapped_column(CITEXT)
    purpose: Mapped[str]
    token_hash: Mapped[str]
    attempts: Mapped[int] = mapped_column(server_default="0")
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]

    __table_args__ = (
        check_in("purpose", "email_otp", "password_setup", "password_reset"),
        Index("ix_auth_tokens_lookup", "email", "purpose", postgresql_where=text("used_at IS NULL")),
    )
