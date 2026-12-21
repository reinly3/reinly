"""Analytics tables (migration 0012, docs/architecture/23-analytics.md)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    Numeric,
    SmallInteger,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from reinly_server.core.db import SCHEMA, Base, IdModel

METRICS = (
    "action_count",
    "blocked_count",
    "high_risk_count",
    "avg_risk_score",
    "pending_approvals",
    "oldest_pending_approval_minutes",
    "cost_usd",
    "anomalies",
)


class AlertRule(IdModel):
    __tablename__ = "alert_rules"
    __table_args__ = (
        CheckConstraint("id ~ '^alr_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        CheckConstraint(
            "metric IN ('action_count', 'blocked_count', 'high_risk_count', 'avg_risk_score', "
            "'pending_approvals', 'oldest_pending_approval_minutes', 'cost_usd', 'anomalies')",
            name="metric",
        ),
        CheckConstraint("threshold >= 0", name="threshold_not_negative"),
        CheckConstraint("window_minutes BETWEEN 5 AND 10080", name="window_range"),
        CheckConstraint("cooldown_minutes BETWEEN 5 AND 10080", name="cooldown_range"),
        UniqueConstraint("tenant_id", "name"),
    )

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    metric: Mapped[str] = mapped_column(Text, nullable=False)
    agent_id: Mapped[str | None] = mapped_column(Text, ForeignKey("agents.id"))
    threshold: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    window_minutes: Mapped[int] = mapped_column(Integer, nullable=False, server_default="60")
    cooldown_minutes: Mapped[int] = mapped_column(Integer, nullable=False, server_default="60")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_by: Mapped[str] = mapped_column(Text, ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_fired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AlertEvent(Base):
    __tablename__ = "alert_events"
    __table_args__ = (
        Index("ix_alert_events_tenant_id_fired_at", "tenant_id", "fired_at"),
        Index("ix_alert_events_unsent", "fired_at", postgresql_where=text("notified_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    rule_id: Mapped[str] = mapped_column(
        Text, ForeignKey("alert_rules.id", ondelete="CASCADE"), nullable=False
    )
    value: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    threshold: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    fired_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ReportRun(Base):
    __tablename__ = "report_runs"
    __table_args__ = (CheckConstraint("week ~ '^[0-9]{4}-W[0-9]{2}$'", name="week_format"),)

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), primary_key=True)
    week: Mapped[str] = mapped_column(Text, primary_key=True)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AnalyticsRefresh(Base):
    __tablename__ = "analytics_refresh"

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# The materialized view lives outside Base.metadata on purpose: it is created and refreshed by
# SQL (migration 0012, workers), never by the ORM or Alembic autogenerate.
risk_daily = Table(
    "analytics_risk_daily",
    MetaData(schema=SCHEMA),
    Column("tenant_id", Text),
    Column("agent_id", Text),
    Column("day", Date),
    Column("category", Text),
    Column("actions", BigInteger),
    Column("score_sum", BigInteger),
    Column("score_max", SmallInteger),
)
