"""Audit hash chain: sealing and signed checkpoints (5.2.5, 10-audit-integrity.md §3-5).

    entry_i     = {tenant_id, chain_index, id, occurred_at, event_type, actor_type,
                   actor_id, subject_type, subject_id, request_id, data}
    hash_i      = SHA-256(prev_hash_i || UTF-8(JCS(entry_i)))        prev_hash_1 = 32 zero bytes

Requests insert audit rows unsealed (``hash IS NULL``). The sealer assigns ``chain_index``,
``prev_hash`` and ``hash`` in insertion order, one tenant at a time, under a PostgreSQL
advisory lock so only one worker seals a tenant. The ``audit_guard`` trigger allows exactly
this one update per row. A signed checkpoint of the head is written every
``audit_checkpoint_interval_s``.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reinly_server.actions.canonical import jcs
from reinly_server.audit.models import ZERO_HASH, AuditChainHead, AuditCheckpoint, AuditLog
from reinly_server.core.security import derive_key
from reinly_server.tenancy.models import Tenant

logger = logging.getLogger("reinly.audit")

ADVISORY_LOCK_NAMESPACE = 72_0501  # arbitrary, constant: "audit sealer"


def format_occurred_at(moment: datetime) -> str:
    """RFC 3339 UTC with microseconds, e.g. 2027-01-15T10:00:00.000000Z."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def chain_entry(row: AuditLog, chain_index: int) -> dict[str, Any]:
    return {
        "tenant_id": row.tenant_id,
        "chain_index": chain_index,
        "id": row.id,
        "occurred_at": format_occurred_at(row.occurred_at),
        "event_type": row.event_type,
        "actor_type": row.actor_type,
        "actor_id": row.actor_id,
        "subject_type": row.subject_type,
        "subject_id": row.subject_id,
        "request_id": row.request_id,
        "data": row.data,
    }


def entry_hash(prev_hash: bytes, entry: dict[str, Any]) -> bytes:
    return hashlib.sha256(prev_hash + jcs(entry).encode("utf-8")).digest()


class CheckpointSigner:
    """Ed25519 key for checkpoints, separate from the token keys (10 §5)."""

    def __init__(self, master_secret: str) -> None:
        seed = derive_key(master_secret, "audit-checkpoint-ed25519")
        self._key = Ed25519PrivateKey.from_private_bytes(seed)
        raw = self._key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.key_id = "audit-" + hashlib.sha256(raw).hexdigest()[:16]

    @staticmethod
    def message(tenant_id: str, chain_index: int, digest: bytes) -> bytes:
        return f"reinly-audit-checkpoint|{tenant_id}|{chain_index}|{digest.hex()}".encode()

    def sign(self, tenant_id: str, chain_index: int, digest: bytes) -> bytes:
        return self._key.sign(self.message(tenant_id, chain_index, digest))

    def verify(self, tenant_id: str, chain_index: int, digest: bytes, signature: bytes) -> bool:
        try:
            self._key.public_key().verify(signature, self.message(tenant_id, chain_index, digest))
        except InvalidSignature:
            return False
        return True


@dataclass(frozen=True)
class SealResult:
    tenant_id: str
    sealed: int
    last_index: int
    checkpoint: bool


async def _head_for_update(session: AsyncSession, tenant_id: str) -> AuditChainHead:
    head = await session.scalar(
        select(AuditChainHead).where(AuditChainHead.tenant_id == tenant_id).with_for_update()
    )
    if head is None:
        head = AuditChainHead(
            tenant_id=tenant_id, last_index=0, last_hash=ZERO_HASH, updated_at=datetime.now(UTC)
        )
        session.add(head)
        await session.flush()
    return head


async def seal_tenant(
    session: AsyncSession,
    tenant_id: str,
    *,
    batch: int,
    signer: CheckpointSigner,
    checkpoint_interval_s: int,
) -> SealResult | None:
    """Seal up to ``batch`` rows of one tenant in the session's transaction.

    Returns ``None`` if another worker holds this tenant's lock.
    """
    locked = await session.scalar(
        text("SELECT pg_try_advisory_xact_lock(:ns, hashtext(:tenant))"),
        {"ns": ADVISORY_LOCK_NAMESPACE, "tenant": tenant_id},
    )
    if not locked:
        return None
    head = await _head_for_update(session, tenant_id)
    rows = (
        await session.scalars(
            select(AuditLog)
            .where(AuditLog.tenant_id == tenant_id, AuditLog.hash.is_(None))
            .order_by(AuditLog.id)
            .limit(batch)
        )
    ).all()
    now = datetime.now(UTC)
    index, prev = head.last_index, head.last_hash
    for row in rows:
        index += 1
        digest = entry_hash(prev, chain_entry(row, index))
        await session.execute(
            update(AuditLog)
            .where(AuditLog.id == row.id, AuditLog.occurred_at == row.occurred_at)
            .values(chain_index=index, prev_hash=prev, hash=digest, sealed_at=now)
            .execution_options(synchronize_session=False)
        )
        prev = digest
    if rows:
        head.last_index, head.last_hash, head.updated_at = index, prev, now
    checkpoint = await _maybe_checkpoint(session, head, signer, checkpoint_interval_s, now)
    return SealResult(tenant_id, len(rows), head.last_index, checkpoint)


async def _maybe_checkpoint(
    session: AsyncSession,
    head: AuditChainHead,
    signer: CheckpointSigner,
    interval_s: int,
    now: datetime,
    *,
    force: bool = False,
) -> bool:
    if head.last_index == 0:
        return False
    latest = await session.scalar(
        select(AuditCheckpoint)
        .where(AuditCheckpoint.tenant_id == head.tenant_id)
        .order_by(AuditCheckpoint.chain_index.desc())
        .limit(1)
    )
    if latest is not None:
        if latest.chain_index >= head.last_index:
            return False
        if not force and latest.created_at > now - timedelta(seconds=interval_s):
            return False
    session.add(
        AuditCheckpoint(
            tenant_id=head.tenant_id,
            chain_index=head.last_index,
            hash=head.last_hash,
            key_id=signer.key_id,
            signature=signer.sign(head.tenant_id, head.last_index, head.last_hash),
            created_at=now,
        )
    )
    await session.flush()
    return True


async def force_checkpoint(session: AsyncSession, tenant_id: str, signer: CheckpointSigner) -> bool:
    head = await _head_for_update(session, tenant_id)
    return await _maybe_checkpoint(session, head, signer, 0, datetime.now(UTC), force=True)


async def tenants_with_unsealed_rows(session: AsyncSession) -> list[str]:
    result = await session.scalars(
        select(AuditLog.tenant_id)
        .where(AuditLog.hash.is_(None), AuditLog.tenant_id.in_(select(Tenant.id)))
        .group_by(AuditLog.tenant_id)
    )
    return list(result.all())


async def seal_all(
    session_factory: async_sessionmaker[AsyncSession],
    signer: CheckpointSigner,
    *,
    batch: int = 1000,
    checkpoint_interval_s: int = 3600,
) -> list[SealResult]:
    """One sealing pass over every tenant with unsealed rows (one transaction per tenant)."""
    async with session_factory() as session:
        tenants = await tenants_with_unsealed_rows(session)
    results: list[SealResult] = []
    for tenant_id in tenants:
        async with session_factory() as session, session.begin():
            result = await seal_tenant(
                session,
                tenant_id,
                batch=batch,
                signer=signer,
                checkpoint_interval_s=checkpoint_interval_s,
            )
        if result is not None:
            results.append(result)
    return results


async def oldest_unsealed_age_s(session: AsyncSession, tenant_id: str | None = None) -> float:
    stmt = select(func.min(AuditLog.occurred_at)).where(AuditLog.hash.is_(None))
    if tenant_id is not None:
        stmt = stmt.where(AuditLog.tenant_id == tenant_id)
    oldest = await session.scalar(stmt)
    if oldest is None:
        return 0.0
    return max(0.0, (datetime.now(UTC) - oldest).total_seconds())
