"""Gateway-only tables (database design: gateway.*)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    LargeBinary,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from reinly_server.core.db import Base

GATEWAY_SCHEMA = "gateway"


class Credential(Base):
    __tablename__ = "credentials"
    __table_args__ = (
        CheckConstraint("id ~ '^crd_[0-9A-HJKMNP-TV-Z]{26}$'", name="id_format"),
        UniqueConstraint("tenant_id", "target_kind", "target_name"),
        {"schema": GATEWAY_SCHEMA},
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    target_kind: Mapped[str] = mapped_column(Text, nullable=False)
    target_name: Mapped[str] = mapped_column(Text, nullable=False)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    dek_wrapped: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    kek_id: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ConsumedToken(Base):
    __tablename__ = "consumed_tokens"
    __table_args__ = ({"schema": GATEWAY_SCHEMA},)

    jti: Mapped[str] = mapped_column(Text, primary_key=True)
    action_id: Mapped[str] = mapped_column(Text, nullable=False)
    consumed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ExecutionJournal(Base):
    __tablename__ = "execution_journal"
    __table_args__ = ({"schema": GATEWAY_SCHEMA},)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    action_id: Mapped[str] = mapped_column(Text, nullable=False)
    jti: Mapped[str] = mapped_column(
        Text, ForeignKey(f"{GATEWAY_SCHEMA}.consumed_tokens.jti"), nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
