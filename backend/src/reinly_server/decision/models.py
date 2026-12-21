"""Decisions (database design: reinly.decisions). One per evaluated action, immutable."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ENUM, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from reinly_server.agents.models import RiskCategoryEnum as CategoryEnum
from reinly_server.core.db import SCHEMA, IdModel

OUTCOMES = ("allow", "require_approval", "require_flagged_approval", "deny")
DecisionOutcomeEnum = ENUM(*OUTCOMES, name="decision_outcome", schema=SCHEMA, create_type=False)


class DecisionRecord(IdModel):
    __tablename__ = "decisions"
    __table_args__ = (
        CheckConstraint("id ~ '^dec_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        CheckConstraint("risk_score BETWEEN 0 AND 100", name="risk_score_range"),
        CheckConstraint(
            "(outcome = 'deny') = (category = 'PROHIBITED') "
            "OR (outcome = 'deny' AND coalesce(reason_code, '') = 'GATEWAY_MODE_REQUIRED')",
            name="deny_is_prohibited",
        ),
        UniqueConstraint("action_id"),
        Index("ix_decisions_tenant_category", "tenant_id", "category", "decided_at"),
        Index("ix_decisions_tenant_id_decided_at", "tenant_id", "decided_at"),
    )

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    action_id: Mapped[str] = mapped_column(Text, ForeignKey("actions.id"), nullable=False)
    outcome: Mapped[str] = mapped_column(DecisionOutcomeEnum, nullable=False)
    category: Mapped[str] = mapped_column(CategoryEnum, nullable=False)
    risk_score: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    reason_code: Mapped[str | None] = mapped_column(Text)
    risk_explanation: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    matched_rules: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    policy_set_version_id: Mapped[str] = mapped_column(
        Text, ForeignKey("policy_set_versions.id"), nullable=False
    )
    risk_config_version_id: Mapped[str] = mapped_column(
        Text, ForeignKey("risk_config_versions.id"), nullable=False
    )
    evaluation_ms: Mapped[float] = mapped_column(Float(precision=24), nullable=False)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
