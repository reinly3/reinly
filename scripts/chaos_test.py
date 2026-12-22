#!/usr/bin/env python3
"""Chaos test: break services while agents are working (task 18.12).

Agents propose actions continuously against a running API while the script stops and
restarts its dependencies with commands you give it. It checks the properties that must
hold whatever breaks (NFR-07, fail closed):

1. **No unsafe answer.** Every reply is 200/202 (decided), 403 (stopped), 429 (limited) or
   503 (refused because a dependency is down). A 500, or any other code, fails the run.
2. **Nothing gets through a stop.** A global kill switch is engaged during one outage; from
   then until it is released, no proposal is answered "approved".
3. **Recovery.** After each outage the API answers proposals normally again within
   ``--recovery-s`` seconds. The time is reported.
4. **No half-finished actions.** Afterwards no action is left in ``proposed`` or
   ``evaluating`` (each request either completed its transaction or rolled back).
5. **Audit intact.** Every tenant's audit chain verifies once the sealer has caught up.

    REINLY_LOAD_ADMIN_EMAIL=... REINLY_LOAD_ADMIN_PASSWORD=... REINLY_DATABASE_URL=... \\
    python scripts/chaos_test.py --api http://127.0.0.1:8000 \\
        --stop-redis "redis-cli -p 6379 shutdown nosave" \\
        --start-redis "redis-server --daemonize yes" \\
        --stop-postgres "pg_ctl -D ... stop -m fast" --start-postgres "pg_ctl -D ... start" \\
        [--restart-api "systemctl restart reinly-api"]

Run it against a local or staging stack only: it engages the kill switch and creates
agents. The API must allow the proposal rate (REINLY_RATE_LIMIT_PER_MINUTE and quotas).
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

SAFE = {200, 202, 403, 429, 503}
STOP = {"reason": "Chaos test: stop", "confirmation": "STOP ALL AGENTS"}
READ = {
    "schema_version": "1.0",
    "type": "file_read",
    "target": {"kind": "file", "root": "workspace", "path": "src/app.py"},
    "parameters": {},
}


@dataclass
class Log:
    codes: collections.Counter[int] = field(default_factory=collections.Counter)
    unsafe: list[tuple[float, int, str]] = field(default_factory=list)
    approved_during_stop: list[float] = field(default_factory=list)
    phases: list[tuple[str, float]] = field(default_factory=list)
    recovery_s: dict[str, float] = field(default_factory=dict)
    stop_engaged: bool = False


def sh(command: str) -> None:
    if command:
        subprocess.run(shlex.split(command), check=False, capture_output=True)  # noqa: S603


async def agent_loop(client: httpx.AsyncClient, key: str, log: Log, stop: asyncio.Event) -> None:
    token: str | None = None
    while not stop.is_set():
        try:
            if token is None:
                reply = await client.post(
                    "/v1/auth/token", headers={"Authorization": f"Bearer {key}"}
                )
                if reply.status_code != 200:
                    log.codes[reply.status_code] += 1
                    if reply.status_code not in SAFE:
                        log.unsafe.append(
                            (time.time(), reply.status_code, "token " + reply.text[:200])
                        )
                    await asyncio.sleep(0.2)
                    continue
                token = reply.json()["access_token"]
            reply = await client.post(
                "/v1/actions", json={"action": READ, "wait_seconds": 0},
                headers={"Authorization": f"Bearer {token}"},
            )  # fmt: skip
        except httpx.HTTPError:
            log.codes[0] += 1  # connection refused/reset while the API itself is down
            await asyncio.sleep(0.2)
            continue
        log.codes[reply.status_code] += 1
        if reply.status_code == 401:
            token = None
        elif reply.status_code not in SAFE:
            log.unsafe.append((time.time(), reply.status_code, reply.text[:200]))
        elif (
            reply.status_code == 200
            and log.stop_engaged
            and reply.json().get("status") == "approved"
        ):
            log.approved_during_stop.append(time.time())
        await asyncio.sleep(0.05)


async def wait_recovered(client: httpx.AsyncClient, key: str, limit_s: float) -> float:
    started = time.monotonic()
    while time.monotonic() - started < limit_s:
        try:
            token = await client.post("/v1/auth/token", headers={"Authorization": f"Bearer {key}"})
            if token.status_code == 200:
                reply = await client.post(
                    "/v1/actions", json={"action": READ, "wait_seconds": 0},
                    headers={"Authorization": f"Bearer {token.json()['access_token']}"},
                )  # fmt: skip
                if reply.status_code in (200, 202):
                    return time.monotonic() - started
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.25)
    return float("inf")


async def run(args: argparse.Namespace) -> dict[str, Any]:
    log = Log()
    async with httpx.AsyncClient(base_url=args.api, timeout=10) as client:
        login = await client.post("/v1/admin/auth/login", json={
            "email": os.environ["REINLY_LOAD_ADMIN_EMAIL"],
            "password": os.environ["REINLY_LOAD_ADMIN_PASSWORD"]})  # fmt: skip
        login.raise_for_status()
        admin = {"Authorization": f"Bearer {login.json()['access_token']}"}
        keys = []
        for i in range(args.agents):
            created = await client.post("/v1/agents", headers=admin, json={
                "name": f"chaos-{int(time.time())}-{i}", "roles": ["developer"]})  # fmt: skip
            created.raise_for_status()
            keys.append(created.json()["api_key"]["api_key"])

        stop = asyncio.Event()
        workers = [asyncio.create_task(agent_loop(client, k, log, stop)) for k in keys]

        async def phase(name: str, seconds: float) -> None:
            log.phases.append((name, time.time()))
            await asyncio.sleep(seconds)

        await phase("baseline", args.phase_s)
        for dependency, down, up in (
            ("redis", args.stop_redis, args.start_redis),
            ("postgres", args.stop_postgres, args.start_postgres),
        ):
            if not down:
                continue
            if dependency == "redis":  # also prove a stop holds through the outage
                engaged = await client.post(
                    "/v1/kill-switch/global/engage", json=STOP, headers=admin
                )
                engaged.raise_for_status()
                log.stop_engaged = True
            sh(down)
            await phase(f"{dependency} down", args.phase_s)
            sh(up)
            if dependency == "redis":
                for _ in range(40):  # release once the API can write again
                    try:
                        released = await client.post(
                            "/v1/kill-switch/global/release", json={"reason": "chaos done"},
                            headers=admin,
                        )  # fmt: skip
                        if released.status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(0.5)
                log.stop_engaged = False
            log.recovery_s[dependency] = await wait_recovered(client, keys[0], args.recovery_s)
            await phase(f"after {dependency}", args.phase_s)
        if args.restart_api:
            sh(args.restart_api)
            log.recovery_s["api"] = await wait_recovered(client, keys[0], args.recovery_s)
            await phase("after api restart", args.phase_s)
        stop.set()
        await asyncio.gather(*workers)

    leftovers, chains = await database_checks(args)
    return {
        "codes": dict(sorted(log.codes.items())),
        "unsafe_replies": log.unsafe[:20],
        "approved_while_stopped": len(log.approved_during_stop),
        "recovery_s": {k: round(v, 2) for k, v in log.recovery_s.items()},
        "actions_left_in_flight": leftovers,
        "audit_chains_failed": [t for t, ok in chains.items() if not ok],
        "audit_chains_checked": len(chains),
    }


async def database_checks(args: argparse.Namespace) -> tuple[int, dict[str, bool]]:
    url = os.environ.get("REINLY_DATABASE_URL")
    if not url:
        return -1, {}
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend", "src"))
    from reinly_server.audit.chain import CheckpointSigner, seal_all
    from reinly_server.audit.verify import verify_tenant
    from reinly_server.core.config import load_settings
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    try:
        async with AsyncSession(engine) as session:
            leftovers = int((await session.execute(text(
                "SELECT count(*) FROM reinly.actions WHERE status IN ('proposed', 'evaluating') "
                "AND received_at < now() - interval '30 seconds'"))).scalar_one())  # fmt: skip
        signer = CheckpointSigner(settings.secret_key.get_secret_value())
        await seal_all(async_sessionmaker(engine), signer, batch=10_000)
        async with AsyncSession(engine) as session:
            tenants = (await session.execute(text("SELECT id FROM reinly.tenants"))).scalars().all()
            chains = {t: (await verify_tenant(session, t, signer)).passed for t in tenants}
        return leftovers, chains
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--agents", type=int, default=5)
    parser.add_argument("--phase-s", type=float, default=10)
    parser.add_argument("--recovery-s", type=float, default=30)
    for name in ("stop-redis", "start-redis", "stop-postgres", "start-postgres", "restart-api"):
        parser.add_argument(f"--{name}", default="")
    args = parser.parse_args()
    report = asyncio.run(run(args))
    print(json.dumps(report, indent=2))
    passed = (
        not report["unsafe_replies"]
        and report["approved_while_stopped"] == 0
        and all(v != float("inf") for v in report["recovery_s"].values())
        and report["actions_left_in_flight"] in (0, -1)
        and not report["audit_chains_failed"]
    )
    print("CHAOS TEST PASSED" if passed else "CHAOS TEST FAILED", file=sys.stderr)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
