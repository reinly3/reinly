"""Issued execution tokens (database design: reinly.execution_tokens)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from reinly_server.core.db import Base


class ExecutionToken(Base):
    __tablename__ = "execution_tokens"
    __table_args__ = (Index("ix_execution_tokens_action_id", "action_id"),)

    jti: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    action_id: Mapped[str] = mapped_column(Text, ForeignKey("actions.id"), nullable=False)
    decision_id: Mapped[str] = mapped_column(Text, ForeignKey("decisions.id"), nullable=False)
    approval_id: Mapped[str | None] = mapped_column(Text, ForeignKey("approvals.id"))
    key_id: Mapped[str] = mapped_column(Text, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
