"""Dashboard users and their sessions (database design: reinly.users, reinly.user_sessions)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ENUM, INET
from sqlalchemy.orm import Mapped, mapped_column

from reinly_server.core.db import SCHEMA, CreatedAtMixin, IdModel

USER_ROLES = ("superadmin", "approver", "auditor")
USER_STATUSES = ("active", "disabled")
UserRoleEnum = ENUM(*USER_ROLES, name="user_role", schema=SCHEMA, create_type=False)
UserStatusEnum = ENUM(*USER_STATUSES, name="user_status", schema=SCHEMA, create_type=False)


class User(CreatedAtMixin, IdModel):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("id ~ '^usr_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        UniqueConstraint("tenant_id", "email"),
        UniqueConstraint("oidc_issuer", "oidc_subject"),
        CheckConstraint(
            "(oidc_issuer IS NULL) = (oidc_subject IS NULL)", name="oidc_identity_complete"
        ),
    )

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    email: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    password_hash: Mapped[str | None] = mapped_column(Text)  # argon2id; NULL = no password login
    oidc_issuer: Mapped[str | None] = mapped_column(Text)  # SSO identity (17.11)
    oidc_subject: Mapped[str | None] = mapped_column(Text)
    role: Mapped[str] = mapped_column(UserRoleEnum, nullable=False)
    status: Mapped[str] = mapped_column(UserStatusEnum, nullable=False, server_default="active")
    failed_login_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    erased_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # 18.7


class UserSession(CreatedAtMixin, IdModel):
    __tablename__ = "user_sessions"
    __table_args__ = (
        CheckConstraint("id ~ '^ses_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        Index(
            "ix_user_sessions_user_id_active",
            "user_id",
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    user_id: Mapped[str] = mapped_column(Text, ForeignKey("users.id"), nullable=False)
    refresh_token_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user_agent: Mapped[str | None] = mapped_column(Text)
    ip: Mapped[str | None] = mapped_column(INET)


__all__ = ["USER_ROLES", "USER_STATUSES", "User", "UserSession"]
