"""Policy, role, version and registry tables (database design: policies & roles, registry)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, ENUM, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from reinly_server.core.db import SCHEMA, Base, CreatedAtMixin, IdModel

PolicyKindEnum = ENUM("Policy", "Role", name="policy_kind", schema=SCHEMA, create_type=False)
TargetKindEnum = ENUM(
    "file", "terminal", "database", "http", "git", "other", name="target_kind", schema=SCHEMA,
    create_type=False,
)  # fmt: skip
SensitivityEnum = ENUM(
    "public", "internal", "confidential", "restricted", name="sensitivity", schema=SCHEMA,
    create_type=False,
)  # fmt: skip
EnvironmentEnum = ENUM(
    "production", "staging", "dev", name="environment", schema=SCHEMA, create_type=False
)


class PolicyDocument(CreatedAtMixin, IdModel):
    __tablename__ = "policy_documents"
    __table_args__ = (
        CheckConstraint("id ~ '^pol_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        UniqueConstraint("tenant_id", "kind", "name"),
    )

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    kind: Mapped[str] = mapped_column(PolicyKindEnum, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PolicyDocumentVersion(CreatedAtMixin, IdModel):
    __tablename__ = "policy_document_versions"
    __table_args__ = (
        CheckConstraint("id ~ '^pdv_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        CheckConstraint("version > 0", name="version_positive"),
        UniqueConstraint("document_id", "version"),
    )

    document_id: Mapped[str] = mapped_column(
        Text, ForeignKey("policy_documents.id"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    source_yaml: Mapped[str | None] = mapped_column(Text)
    change_note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(Text, ForeignKey("users.id"))


class PolicySetVersion(CreatedAtMixin, IdModel):
    __tablename__ = "policy_set_versions"
    __table_args__ = (
        CheckConstraint("id ~ '^psv_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        CheckConstraint("version > 0", name="version_positive"),
        UniqueConstraint("tenant_id", "version"),
    )

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    document_version_ids: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    created_by: Mapped[str | None] = mapped_column(Text, ForeignKey("users.id"))


class AgentRole(Base):
    __tablename__ = "agent_roles"
    __table_args__ = (PrimaryKeyConstraint("agent_id", "role_document_id"),)

    agent_id: Mapped[str] = mapped_column(
        Text, ForeignKey("agents.id", ondelete="CASCADE"), nullable=False
    )
    role_document_id: Mapped[str] = mapped_column(
        Text, ForeignKey("policy_documents.id"), nullable=False
    )
    granted_by: Mapped[str | None] = mapped_column(Text, ForeignKey("users.id"))
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Target(CreatedAtMixin, IdModel):
    __tablename__ = "targets"
    __table_args__ = (
        CheckConstraint("id ~ '^tgt_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        UniqueConstraint("tenant_id", "kind", "name"),
    )

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    kind: Mapped[str] = mapped_column(TargetKindEnum, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    sensitivity: Mapped[str] = mapped_column(
        SensitivityEnum, nullable=False, server_default="internal"
    )
    environment: Mapped[str | None] = mapped_column(EnvironmentEnum)
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'")
    )
    executor_ready: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )


class ResourceLabel(IdModel):
    __tablename__ = "resource_labels"
    __table_args__ = (
        CheckConstraint("id ~ '^rsl_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        UniqueConstraint("tenant_id", "pattern"),
    )

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    pattern: Mapped[str] = mapped_column(Text, nullable=False)
    sensitivity: Mapped[str | None] = mapped_column(SensitivityEnum)
    environment: Mapped[str | None] = mapped_column(EnvironmentEnum)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="100")
    description: Mapped[str | None] = mapped_column(Text)
