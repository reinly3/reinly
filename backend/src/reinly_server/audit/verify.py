"""Audit log verification (5.2.9, 10-audit-integrity.md §6).

Checks, per tenant:

1. **chain**: rows in ``chain_index`` order are contiguous, each ``prev_hash`` is the previous
   row's hash, and every hash recomputes;
2. **head**: the last row matches ``audit_chain_heads``;
3. **checkpoints**: every signature is valid and matches the row at its index;
4. **freshness**: no row unsealed for longer than ``FRESHNESS_LIMIT_S``;
5. **completeness**: every action has its ``action.proposed`` entry (SM-01).

The first failure is reported with its chain index, check and message.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Action
from reinly_server.audit.chain import (
    CheckpointSigner,
    chain_entry,
    entry_hash,
    oldest_unsealed_age_s,
)
from reinly_server.audit.models import ZERO_HASH, AuditChainHead, AuditCheckpoint, AuditLog

FRESHNESS_LIMIT_S = 300
PAGE = 1000


@dataclass
class VerifyResult:
    checks: dict[str, bool] = field(
        default_factory=lambda: {
            "chain": True,
            "head": True,
            "checkpoints": True,
            "freshness": True,
            "completeness": True,
        }
    )
    checked_entries: int = 0
    first_failure: dict[str, Any] | None = None

    @property
    def passed(self) -> bool:
        return all(self.checks.values())

    def fail(self, check: str, message: str, chain_index: int | None = None) -> None:
        self.checks[check] = False
        if self.first_failure is None:
            self.first_failure = {"chain_index": chain_index, "check": check, "message": message}


async def _row_at(session: AsyncSession, tenant_id: str, index: int) -> AuditLog | None:
    return await session.scalar(
        select(AuditLog).where(AuditLog.tenant_id == tenant_id, AuditLog.chain_index == index)
    )


async def verify_tenant(
    session: AsyncSession, tenant_id: str, signer: CheckpointSigner, *, from_index: int = 1
) -> VerifyResult:
    result = VerifyResult()
    first = await session.scalar(
        select(AuditLog.chain_index)
        .where(AuditLog.tenant_id == tenant_id, AuditLog.chain_index.is_not(None))
        .order_by(AuditLog.chain_index)
        .limit(1)
    )
    start = max(from_index, first or 1)
    expected_index = start
    if start == 1:
        prev: bytes | None = ZERO_HASH
    else:
        before = await _row_at(session, tenant_id, start - 1)
        prev = before.hash if before is not None else None  # removed by retention: trust anchor

    last_index, last_hash = start - 1, prev
    while True:
        rows = (
            await session.scalars(
                select(AuditLog)
                .where(
                    AuditLog.tenant_id == tenant_id,
                    AuditLog.chain_index >= expected_index,
                )
                .order_by(AuditLog.chain_index)
                .limit(PAGE)
            )
        ).all()
        if not rows:
            break
        for row in rows:
            index = row.chain_index or 0
            if index != expected_index:
                result.fail("chain", f"gap: expected index {expected_index}, found {index}", index)
                expected_index = index
            if prev is not None and row.prev_hash != prev:
                result.fail("chain", "prev_hash does not match the previous row", index)
            base = row.prev_hash if prev is None else prev
            recomputed = entry_hash(base or ZERO_HASH, chain_entry(row, index))
            if recomputed != row.hash:
                result.fail("chain", "hash does not match the entry's content", index)
            prev = row.hash
            last_index, last_hash = index, row.hash
            expected_index = index + 1
            result.checked_entries += 1
        session.expunge_all()  # keep memory flat on long chains

    head = await session.get(AuditChainHead, tenant_id)
    head_differs = head is not None and (
        head.last_index != last_index or head.last_hash != last_hash
    )
    if head is not None and head_differs and (last_index or head.last_index):
        result.fail(
            "head", f"chain ends at {last_index}, head says {head.last_index}", head.last_index
        )

    checkpoints = (
        await session.scalars(
            select(AuditCheckpoint)
            .where(AuditCheckpoint.tenant_id == tenant_id)
            .order_by(AuditCheckpoint.chain_index)
        )
    ).all()
    for checkpoint in checkpoints:
        if not signer.verify(
            tenant_id, checkpoint.chain_index, checkpoint.hash, checkpoint.signature
        ):
            result.fail("checkpoints", "invalid checkpoint signature", checkpoint.chain_index)
            continue
        anchored = await _row_at(session, tenant_id, checkpoint.chain_index)
        if anchored is not None and anchored.hash != checkpoint.hash:
            result.fail(
                "checkpoints", "row does not match its signed checkpoint", checkpoint.chain_index
            )

    if await oldest_unsealed_age_s(session, tenant_id) > FRESHNESS_LIMIT_S:
        result.fail("freshness", f"rows unsealed for more than {FRESHNESS_LIMIT_S} s")

    missing = await session.scalar(
        select(Action.id)
        .where(
            Action.tenant_id == tenant_id,
            ~exists().where(
                and_(
                    AuditLog.subject_type == "action",
                    AuditLog.subject_id == Action.id,
                    AuditLog.event_type == "action.proposed",
                )
            ),
        )
        .limit(1)
    )
    if missing is not None:
        result.fail("completeness", f"action {missing} has no action.proposed audit entry")
    return result
