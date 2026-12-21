"""Cost tracker tables (migration 0011, docs/architecture/22-cost-tracker.md)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from reinly_server.core.db import Base, IdModel


class ModelPrice(IdModel):
    """USD per million tokens for one provider/model from ``effective_from`` on."""

    __tablename__ = "model_pricing"
    __table_args__ = (
        CheckConstraint("id ~ '^prc_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        CheckConstraint("input_per_mtok >= 0 AND output_per_mtok >= 0", name="prices_not_negative"),
        CheckConstraint(
            "provider = lower(provider) AND model = lower(model)", name="names_lowercase"
        ),
        UniqueConstraint("tenant_id", "provider", "model", "effective_from"),
    )

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    input_per_mtok: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    output_per_mtok: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    change_note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(Text, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class LlmUsage(Base):
    __tablename__ = "llm_usage"
    __table_args__ = (
        CheckConstraint("source IN ('sdk', 'gateway')", name="source"),
        CheckConstraint("input_tokens >= 0 AND output_tokens >= 0", name="tokens_not_negative"),
        CheckConstraint("(cost_usd IS NULL) = (pricing_id IS NULL)", name="priced_together"),
        Index("ix_llm_usage_tenant_id_occurred_at", "tenant_id", "occurred_at"),
        Index("ix_llm_usage_agent_id_occurred_at", "agent_id", "occurred_at"),
        Index(
            "ix_llm_usage_unpriced",
            "tenant_id",
            "provider",
            "model",
            postgresql_where=text("cost_usd IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    agent_id: Mapped[str] = mapped_column(Text, ForeignKey("agents.id"), nullable=False)
    action_id: Mapped[str | None] = mapped_column(Text, ForeignKey("actions.id"))
    source: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))
    pricing_id: Mapped[str | None] = mapped_column(Text, ForeignKey("model_pricing.id"))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AgentBudget(Base):
    __tablename__ = "agent_budgets"
    __table_args__ = (
        CheckConstraint("daily_usd IS NOT NULL OR monthly_usd IS NOT NULL", name="has_a_limit"),
        CheckConstraint(
            "(daily_usd IS NULL OR daily_usd > 0) AND (monthly_usd IS NULL OR monthly_usd > 0)",
            name="limits_positive",
        ),
        CheckConstraint("alert_percent BETWEEN 1 AND 100", name="alert_percent_range"),
    )

    agent_id: Mapped[str] = mapped_column(Text, ForeignKey("agents.id"), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    daily_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    monthly_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    alert_percent: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="80")
    auto_suspend: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    updated_by: Mapped[str] = mapped_column(Text, ForeignKey("users.id"), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class BudgetAlert(Base):
    __tablename__ = "budget_alerts"
    __table_args__ = (
        CheckConstraint("period IN ('day', 'month')", name="period"),
        CheckConstraint("level IN ('warning', 'exceeded')", name="level"),
        UniqueConstraint("agent_id", "period", "period_start", "level"),
        Index(
            "ix_budget_alerts_unsent", "created_at", postgresql_where=text("notified_at IS NULL")
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    agent_id: Mapped[str] = mapped_column(Text, ForeignKey("agents.id"), nullable=False)
    period: Mapped[str] = mapped_column(Text, nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    level: Mapped[str] = mapped_column(Text, nullable=False)
    spent_usd: Mapped[Decimal] = mapped_column(Numeric(20, 10), nullable=False)
    limit_usd: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    suspended: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
