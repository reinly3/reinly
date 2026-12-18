"""Audit log operations (5.2.5, 5.2.9, 5.2.10).

    python -m reinly_server.audit.cli verify [--tenant default] [--from-index N]
    python -m reinly_server.audit.cli seal
    python -m reinly_server.audit.cli partitions
    python -m reinly_server.audit.cli retention [--apply]

``retention`` lists the monthly partitions older than ``REINLY_AUDIT_RETENTION_DAYS``. With
``--apply`` it first seals everything, records ``audit.retention_truncated`` (last chain index
and hash of the removed range) for each tenant, forces a signed checkpoint, then drops the
partitions. Verification afterwards starts from the remaining rows (10-audit-integrity.md §5).
Run it as the database owner; the application role can't drop partitions. Rows in the
default partition (written before monthly partitions existed) are not removed by it.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.audit.chain import CheckpointSigner, force_checkpoint, seal_all
from reinly_server.audit.models import AuditLog
from reinly_server.audit.service import AuditService
from reinly_server.audit.verify import verify_tenant
from reinly_server.core.config import Settings, load_settings
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.tenancy.models import Tenant
from reinly_server.tenancy.repository import TenantRepository

PARTITIONS_SQL = text(
    """
    SELECT c.relname AS name,
           pg_get_expr(c.relpartbound, c.oid) AS bound
    FROM pg_inherits i
    JOIN pg_class c ON c.oid = i.inhrelid
    JOIN pg_class p ON p.oid = i.inhparent
    JOIN pg_namespace n ON n.oid = p.relnamespace
    WHERE n.nspname = 'reinly' AND p.relname = 'audit_log'
      AND c.relname ~ '^audit_log_[0-9]{4}_[0-9]{2}$'
    ORDER BY c.relname
    """
)


def _partition_end(name: str) -> datetime:
    year, month = int(name[-7:-3]), int(name[-2:])
    return datetime(year + month // 12, month % 12 + 1, 1, tzinfo=UTC)


async def expired_partitions(session: AsyncSession, retention_days: int) -> list[str]:
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    rows = (await session.execute(PARTITIONS_SQL)).all()
    return [str(r.name) for r in rows if _partition_end(str(r.name)) <= cutoff]


async def _verify(settings: Settings, tenant_name: str, from_index: int) -> int:
    engine = create_engine(settings)
    signer = CheckpointSigner(settings.secret_key.get_secret_value())
    try:
        async with create_session_factory(engine)() as session:
            tenant = await TenantRepository(session).get_by_name(tenant_name)
            if tenant is None:
                print(f"tenant {tenant_name!r} not found", file=sys.stderr)
                return 2
            result = await verify_tenant(session, tenant.id, signer, from_index=from_index)
        print(
            json.dumps(
                {
                    "tenant_id": tenant.id,
                    "passed": result.passed,
                    "checks": result.checks,
                    "checked_entries": result.checked_entries,
                    "first_failure": result.first_failure,
                },
                indent=2,
            )
        )
        return 0 if result.passed else 1
    finally:
        await engine.dispose()


async def _seal(settings: Settings) -> int:
    engine = create_engine(settings)
    try:
        results = await seal_all(
            create_session_factory(engine),
            CheckpointSigner(settings.secret_key.get_secret_value()),
            batch=settings.audit_seal_batch,
            checkpoint_interval_s=settings.audit_checkpoint_interval_s,
        )
        for r in results:
            print(f"{r.tenant_id}: sealed {r.sealed}, head {r.last_index}")
        return 0
    finally:
        await engine.dispose()


async def _partitions(settings: Settings) -> int:
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            created = await session.scalar(
                text("SELECT reinly.ensure_audit_partitions(:n)"),
                {"n": settings.audit_partitions_ahead},
            )
        print(f"created {created} partition(s)")
        return 0
    finally:
        await engine.dispose()


async def _retention(settings: Settings, apply: bool) -> int:
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    signer = CheckpointSigner(settings.secret_key.get_secret_value())
    try:
        async with factory() as session:
            names = await expired_partitions(session, settings.audit_retention_days)
        print("expired partitions: " + (", ".join(names) or "none"))
        if not apply or not names:
            return 0
        while any(r.sealed for r in await seal_all(factory, signer)):
            pass  # seal everything, so the removed range is fully chained
        for name in names:
            async with factory() as session, session.begin():
                end = _partition_end(name)
                tenants = (await session.scalars(select(Tenant.id))).all()
                for tenant_id in tenants:
                    last = await session.scalar(
                        select(func.max(AuditLog.chain_index)).where(
                            AuditLog.tenant_id == tenant_id, AuditLog.occurred_at < end
                        )
                    )
                    if last is None:
                        continue
                    digest = await session.scalar(
                        select(AuditLog.hash).where(
                            AuditLog.tenant_id == tenant_id, AuditLog.chain_index == last
                        )
                    )
                    await AuditService(session).record(
                        tenant_id=tenant_id,
                        event_type="audit.retention_truncated",
                        actor_type="system",
                        actor_id="retention",
                        subject_type="audit_log",
                        subject_id=tenant_id,
                        data={
                            "partition": name,
                            "before": end.isoformat(),
                            "last_chain_index": last,
                            "last_hash": digest.hex() if digest else None,
                            "retention_days": settings.audit_retention_days,
                        },
                    )
            await seal_all(factory, signer)
            async with factory() as session, session.begin():
                for tenant_id in (await session.scalars(select(Tenant.id))).all():
                    await force_checkpoint(session, tenant_id, signer)
                # name comes from the catalogue and matched ^audit_log_YYYY_MM$ above
                await session.execute(text(f'DROP TABLE reinly."{name}"'))
            print(f"dropped {name}")
        return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m reinly_server.audit.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    verify = commands.add_parser("verify", help="verify the hash chain, checkpoints and more")
    verify.add_argument("--tenant", default="default")
    verify.add_argument("--from-index", type=int, default=1)
    commands.add_parser("seal", help="seal unsealed audit rows now")
    commands.add_parser("partitions", help="create upcoming monthly partitions")
    retention = commands.add_parser("retention", help="list or drop expired partitions")
    retention.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    settings = load_settings()
    if args.command == "verify":
        return asyncio.run(_verify(settings, args.tenant, args.from_index))
    if args.command == "seal":
        return asyncio.run(_seal(settings))
    if args.command == "partitions":
        return asyncio.run(_partitions(settings))
    return asyncio.run(_retention(settings, args.apply))


if __name__ == "__main__":
    sys.exit(main())
