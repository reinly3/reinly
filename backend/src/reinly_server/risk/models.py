"""Risk configuration versions (database design: reinly.risk_config_versions)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Integer, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from reinly_server.core.db import CreatedAtMixin, IdModel


class RiskConfigVersion(CreatedAtMixin, IdModel):
    """Immutable: a change creates a new row and moves the tenant's pointer."""

    __tablename__ = "risk_config_versions"
    __table_args__ = (
        CheckConstraint("id ~ '^rcv_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        CheckConstraint("version > 0", name="version_positive"),
        UniqueConstraint("tenant_id", "version"),
    )

    tenant_id: Mapped[str] = mapped_column(Text, ForeignKey("tenants.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    change_note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(Text, ForeignKey("users.id"))
