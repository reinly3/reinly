"""Approvals and votes (database design: reinly.approvals, reinly.approval_decisions)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ENUM
from sqlalchemy.orm import Mapped, mapped_column

from reinly_server.core.db import SCHEMA, IdModel

APPROVAL_STATUSES = ("pending", "approved", "rejected", "expired", "cancelled", "consumed")
ApprovalStatusEnum = ENUM(
    *APPROVAL_STATUSES, name="approval_status", schema=SCHEMA, create_type=False
)
ApprovalVoteEnum = ENUM("approve", "reject", name="approval_vote", schema=SCHEMA, create_type=False)


class Approval(IdModel):
    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint("id ~ '^apr_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        CheckConstraint("action_hash ~ '^sha256:[0-9a-f]{64}$'", name="action_hash_format"),
        CheckConstraint("length(nonce) = 16", name="nonce_length"),
        CheckConstraint("required_approvals BETWEEN 1 AND 3", name="required_approvals_range"),
        CheckConstraint("expires_at > created_at", name="expiry_after_creation"),
        UniqueConstraint("action_id"),
        Index("ix_approvals_tenant_id_created_at", "tenant_id", "created_at"),
        Index(
            "ix_approvals_pending",
            "tenant_id",
            "expires_at",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    action_id: Mapped[str] = mapped_column(Text, ForeignKey("actions.id"), nullable=False)
    decision_id: Mapped[str] = mapped_column(Text, ForeignKey("decisions.id"), nullable=False)
    action_hash: Mapped[str] = mapped_column(Text, nullable=False)
    nonce: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    status: Mapped[str] = mapped_column(
        ApprovalStatusEnum, nullable=False, server_default="pending"
    )
    flagged: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    required_approvals: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default="1"
    )
    forbid_owner_approval: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    outside_agent_roles: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    final_reason: Mapped[str | None] = mapped_column(Text)


class ApprovalDecision(IdModel):
    __tablename__ = "approval_decisions"
    __table_args__ = (
        CheckConstraint("id ~ '^apd_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        UniqueConstraint("approval_id", "user_id"),
    )

    approval_id: Mapped[str] = mapped_column(Text, ForeignKey("approvals.id"), nullable=False)
    user_id: Mapped[str] = mapped_column(Text, ForeignKey("users.id"), nullable=False)
    vote: Mapped[str] = mapped_column(ApprovalVoteEnum, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    confirmation_ok: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
