"""Agents and their API keys (database design: reinly.agents, reinly.agent_credentials)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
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
from sqlalchemy.dialects.postgresql import ARRAY, ENUM, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from reinly_server.core.db import SCHEMA, CreatedAtMixin, IdModel

AGENT_STATUSES = ("active", "suspended", "deactivated")
ENFORCEMENT_MODES = ("gateway", "advisory")
RISK_CATEGORIES = ("LOW", "MEDIUM", "HIGH", "PROHIBITED")
MAX_DEPTH = 2  # root -> child -> grandchild (05-multi-agent-identity.md rule 4)

AgentStatusEnum = ENUM(*AGENT_STATUSES, name="agent_status", schema=SCHEMA, create_type=False)
EnforcementModeEnum = ENUM(
    *ENFORCEMENT_MODES, name="enforcement_mode", schema=SCHEMA, create_type=False
)
RiskCategoryEnum = ENUM(*RISK_CATEGORIES, name="risk_category", schema=SCHEMA, create_type=False)


class Agent(CreatedAtMixin, IdModel):
    __tablename__ = "agents"
    __table_args__ = (
        CheckConstraint("id ~ '^agt_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        CheckConstraint(f"depth BETWEEN 0 AND {MAX_DEPTH}", name="depth_range"),
        CheckConstraint(
            "max_advisory_category IN ('LOW', 'MEDIUM', 'HIGH')", name="max_advisory_category"
        ),
        CheckConstraint(
            "(parent_id IS NULL AND depth = 0 AND root_id = id) "
            "OR (parent_id IS NOT NULL AND depth > 0)",
            name="tree_shape",
        ),
        UniqueConstraint("tenant_id", "name"),
        Index("ix_agents_root_id", "root_id"),
        Index("ix_agents_parent_id", "parent_id"),
    )

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    owner_user_id: Mapped[str] = mapped_column(Text, ForeignKey("users.id"), nullable=False)
    parent_id: Mapped[str | None] = mapped_column(Text, ForeignKey("agents.id"))
    root_id: Mapped[str] = mapped_column(Text, ForeignKey("agents.id"), nullable=False)
    depth: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    status: Mapped[str] = mapped_column(AgentStatusEnum, nullable=False, server_default="active")
    status_reason: Mapped[str | None] = mapped_column(Text)
    status_changed_by: Mapped[str | None] = mapped_column(Text, ForeignKey("users.id"))
    status_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    enforcement_mode: Mapped[str] = mapped_column(
        EnforcementModeEnum, nullable=False, server_default="gateway"
    )
    max_advisory_category: Mapped[str] = mapped_column(
        RiskCategoryEnum, nullable=False, server_default="MEDIUM"
    )
    framework: Mapped[str | None] = mapped_column(Text)
    framework_version: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'")
    )
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=text("'{}'")
    )
    created_by: Mapped[str | None] = mapped_column(Text, ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AgentCredential(CreatedAtMixin, IdModel):
    __tablename__ = "agent_credentials"
    __table_args__ = (
        CheckConstraint("id ~ '^key_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        Index(
            "ix_agent_credentials_agent_id_active",
            "agent_id",
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    agent_id: Mapped[str] = mapped_column(Text, ForeignKey("agents.id"), nullable=False)
    key_prefix: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    key_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
