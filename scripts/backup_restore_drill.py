#!/usr/bin/env python3
"""Backup and restore drill (task 18.11).

Backs up the Reinly database with ``infra/scripts/db-backup.sh``, restores it into an empty
database with ``infra/scripts/db-restore.sh``, and proves the copy is complete and intact:

1. every table in the ``reinly`` and ``gateway`` schemas has the same number of rows;
2. the audit hash chain and signed checkpoints of **every tenant** verify on the copy;
3. the time for each step is reported: the backup, the restore (the RTO for a database of
   this size) and the checks.

    REINLY_DATABASE_URL=postgresql://... RESTORE_DATABASE_URL=postgresql://.../restore_check \\
    REINLY_SECRET_KEY=... python scripts/backup_restore_drill.py --backup-dir backups

``RESTORE_DATABASE_URL`` must name an existing, empty database you can overwrite; the drill
refuses to restore over the source. ``REINLY_SECRET_KEY`` must be the source deployment's,
or checkpoint signatures can't be verified. ``PG_RUN`` optionally prefixes the PostgreSQL
client commands, e.g. ``docker run --rm --network host -v $PWD:/work -w /work postgres:16``,
so the client tools match the server version. Exit code 0 means the drill passed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

ROOT = Path(__file__).resolve().parents[1]


def _async(url: str) -> str:
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+asyncpg://" + url[len(prefix) :]
    return url


def _run(command: str, env: dict[str, str]) -> str:
    prefix = os.environ.get("PG_RUN", "")
    full = f"{prefix} {command}".strip()
    bash = shutil.which("bash") or "/bin/bash"
    result = subprocess.run(  # noqa: S603 - operator-supplied, documented
        [bash, "-c", full], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise SystemExit(f"command failed ({result.returncode}): {full}\n{result.stderr[-2000:]}")
    return result.stdout.strip()


async def _counts(url: str) -> dict[str, int]:
    engine = create_async_engine(_async(url))
    try:
        async with engine.connect() as conn:
            tables = (
                await conn.execute(
                    text(
                        "SELECT schemaname, tablename FROM pg_tables "
                        "WHERE schemaname IN ('reinly', 'gateway') ORDER BY 1, 2"
                    )
                )
            ).all()
            counts = {}
            for schema, table in tables:
                quoted = f'"{schema}"."{table}"'
                counts[f"{schema}.{table}"] = int(
                    (await conn.execute(text(f"SELECT count(*) FROM {quoted}"))).scalar_one()  # noqa: S608
                )
            return counts
    finally:
        await engine.dispose()


async def _verify_all(url: str, secret_key: str) -> dict[str, bool]:
    sys.path.insert(0, str(ROOT / "backend" / "src"))
    from reinly_server.audit.chain import CheckpointSigner
    from reinly_server.audit.verify import verify_tenant

    engine = create_async_engine(_async(url))
    signer = CheckpointSigner(secret_key)
    try:
        async with AsyncSession(engine) as session:
            tenants = (await session.execute(text("SELECT id FROM reinly.tenants"))).scalars().all()
            return {t: (await verify_tenant(session, t, signer)).passed for t in tenants}
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--backup-dir", default="drill-backups")
    args = parser.parse_args()
    source = os.environ.get("REINLY_DATABASE_URL", "")
    target = os.environ.get("RESTORE_DATABASE_URL", "")
    secret = os.environ.get("REINLY_SECRET_KEY", "")
    if not (source and target):
        parser.error("set REINLY_DATABASE_URL and RESTORE_DATABASE_URL")
    if source.replace("+asyncpg", "") == target.replace("+asyncpg", ""):
        parser.error("RESTORE_DATABASE_URL must not be the source database")
    env = {**os.environ}
    timings: dict[str, float] = {}

    started = time.monotonic()
    backup = _run(f"bash infra/scripts/db-backup.sh {shlex.quote(args.backup_dir)}", env)
    timings["backup_s"] = time.monotonic() - started
    backup = backup.splitlines()[-1]
    local_backup = (
        ROOT / backup.removeprefix("/work/") if backup.startswith("/work/") else Path(backup)
    )
    size = local_backup.stat().st_size if local_backup.exists() else None

    started = time.monotonic()
    _run(f"bash infra/scripts/db-restore.sh {shlex.quote(backup)}", env)
    timings["restore_s"] = time.monotonic() - started

    started = time.monotonic()
    before, after = asyncio.run(_counts(source)), asyncio.run(_counts(target))
    mismatched = {t: (before.get(t), after.get(t)) for t in before.keys() | after.keys()
                  if before.get(t) != after.get(t)}  # fmt: skip
    chains = asyncio.run(_verify_all(target, secret)) if secret else {}
    timings["checks_s"] = time.monotonic() - started

    report = {
        "backup": backup,
        "backup_bytes": size,
        "tables": len(before),
        "rows": sum(before.values()),
        "mismatched_tables": mismatched,
        "tenants_verified": len(chains),
        "tenants_failed": sorted(t for t, ok in chains.items() if not ok),
        "secret_key_given": bool(secret),
        **{k: round(v, 2) for k, v in timings.items()},
    }
    print(json.dumps(report, indent=2))
    passed = not mismatched and not report["tenants_failed"] and bool(secret)
    print("DRILL PASSED" if passed else "DRILL FAILED", file=sys.stderr)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
