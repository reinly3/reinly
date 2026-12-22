"""Actions and execution results (database design: reinly.actions, reinly.executions)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, ENUM, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from reinly_server.actions.lifecycle import STATUSES
from reinly_server.agents.models import EnforcementModeEnum
from reinly_server.core.db import SCHEMA, IdModel

ACTION_TYPES = (
    "file_read",
    "file_write",
    "file_modify",
    "file_delete",
    "terminal_exec",
    "db_query",
    "db_write",
    "api_call",
    "git_commit",
    "git_push",
    "other",
)
ActionTypeEnum = ENUM(*ACTION_TYPES, name="action_type", schema=SCHEMA, create_type=False)
ActionStatusEnum = ENUM(*STATUSES, name="action_status", schema=SCHEMA, create_type=False)
ExecutionStatusEnum = ENUM(
    "succeeded", "failed", "timeout", "cancelled", name="execution_status", schema=SCHEMA,
    create_type=False,
)  # fmt: skip
ResultSourceEnum = ENUM("gateway", "agent", name="result_source", schema=SCHEMA, create_type=False)


class Action(IdModel):
    __tablename__ = "actions"
    __table_args__ = (
        CheckConstraint("id ~ '^act_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        CheckConstraint("action_hash ~ '^sha256:[0-9a-f]{64}$'", name="action_hash_format"),
        CheckConstraint(
            "(status IN ('rejected', 'blocked', 'succeeded', 'failed', 'cancelled')) "
            "= (completed_at IS NOT NULL)",
            name="completed_when_final",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    agent_id: Mapped[str] = mapped_column(Text, ForeignKey("agents.id"), nullable=False)
    type: Mapped[str] = mapped_column(ActionTypeEnum, nullable=False)
    resource: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(ActionStatusEnum, nullable=False)
    reason_code: Mapped[str | None] = mapped_column(Text)
    enforcement_mode: Mapped[str] = mapped_column(EnforcementModeEnum, nullable=False)
    action_hash: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_action: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    context: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'")
    )
    session_id: Mapped[str | None] = mapped_column(Text)
    parent_action_id: Mapped[str | None] = mapped_column(Text, ForeignKey("actions.id"))
    delegation_chain: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'")
    )
    idempotency_key: Mapped[str | None] = mapped_column(Text)
    auto_execute_on_approval: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    parameters_purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # 18.7


class Execution(IdModel):
    __tablename__ = "executions"
    __table_args__ = (
        CheckConstraint("id ~ '^exe_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        CheckConstraint("(source = 'gateway') = (token_jti IS NOT NULL)", name="token_iff_gateway"),
        CheckConstraint("finished_at >= started_at", name="finished_after_start"),
    )

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    action_id: Mapped[str] = mapped_column(
        Text, ForeignKey("actions.id"), nullable=False, unique=True
    )
    token_jti: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(ResultSourceEnum, nullable=False)
    status: Mapped[str] = mapped_column(ExecutionStatusEnum, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(
        Integer,
        Computed("(extract(epoch FROM (finished_at - started_at)) * 1000)::integer"),
    )
    exit_code: Mapped[int | None] = mapped_column(Integer)
    http_status: Mapped[int | None] = mapped_column(SmallInteger)
    rows_affected: Mapped[int | None] = mapped_column(BigInteger)
    result: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'")
    )
    error_code: Mapped[str | None] = mapped_column(Text)
