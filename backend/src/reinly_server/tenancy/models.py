"""Tenant table (database design: reinly.tenants)."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Text
from sqlalchemy.orm import Mapped, mapped_column

from reinly_server.core.db import CreatedAtMixin, IdModel

TENANT_ID_PATTERN = "^ten_[0-9A-HJKMNP-TV-Z]{26}$"


class Tenant(CreatedAtMixin, IdModel):
    __tablename__ = "tenants"
    __table_args__ = (CheckConstraint(f"id ~ '{TENANT_ID_PATTERN}'", name="id_format"),)

    name: Mapped[str] = mapped_column(Text, nullable=False)
    # Policy set in force (Phase 6). FK in migration 0005 (left out here: circular).
    current_policy_set_version_id: Mapped[str | None] = mapped_column(Text)
    # Risk configuration in force (Phase 7). FK in migration 0006 (circular too).
    current_risk_config_version_id: Mapped[str | None] = mapped_column(Text)
