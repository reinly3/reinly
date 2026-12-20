"""Kill switch history (database design: reinly.kill_switch_state)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Identity, Index, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from reinly_server.core.db import Base


class KillSwitchState(Base):
    __tablename__ = "kill_switch_state"
    __table_args__ = (Index("kill_switch_latest_idx", "tenant_id", "agent_id", "changed_at"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    agent_id: Mapped[str | None] = mapped_column(Text, ForeignKey("agents.id"))
    engaged: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    changed_by: Mapped[str] = mapped_column(Text, ForeignKey("users.id"), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
