#!/usr/bin/env python3
"""Decision-path load test (task 14.4; NFR-01, NFR-05, SM-07).

Registers N agents, then has them propose actions as fast as the target rate allows for a
fixed time: mostly LOW file reads (allowed) and some writes to ``.env`` (denied by the
default policy pack). No gateway is needed: allowed actions stop at "approved". Half way
through, one agent is suspended and the script measures how long it takes until that agent
is refused (kill-switch time-to-effect under load).

    REINLY_LOAD_ADMIN_EMAIL=... REINLY_LOAD_ADMIN_PASSWORD=... \\
        python scripts/load_test.py --api http://127.0.0.1:8000 --agents 20 --rate 100 --seconds 60

Reports, as Markdown ready to paste into docs/testing/load-baseline.md:

* client round trip: throughput, errors, p50/p95/p99 latency;
* server-side request time for ``POST /v1/actions`` from the API's Prometheus histogram
  (``reinly_http_request_duration_seconds``, interpolated within buckets);
* decision time (``decisions.evaluation_ms``: policy + risk + decision) when
  ``--database-url`` is given;
* kill-switch time-to-effect.

Needs ``httpx`` (and ``asyncpg`` for ``--database-url``). It creates agents and engages a
suspension, so run it against a local or staging stack, never production. The rate limit
must allow the target rate (REINLY_RATE_LIMIT_PER_MINUTE).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import platform
import random
import re
import statistics
import sys
import time
from dataclasses import dataclass, field

import httpx

READ = {
    "schema_version": "1.0",
    "type": "file_read",
    "target": {"kind": "file", "root": "workspace", "path": "src/app.py"},
    "parameters": {},
}
DENIED = {
    "schema_version": "1.0",
    "type": "file_write",
    "target": {"kind": "file", "root": "workspace", "path": ".env"},
    "parameters": {"content": "X=1\n"},
}
ROUTE = 'method="POST",route="/v1/actions"'


@dataclass
class Results:
    latencies_ms: list[float] = field(default_factory=list)
    statuses: dict[str, int] = field(default_factory=dict)
    errors: dict[str, int] = field(default_factory=dict)
    action_ids: list[str] = field(default_factory=list)

    def add_error(self, key: str) -> None:
        self.errors[key] = self.errors.get(key, 0) + 1


def pct(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    k = (len(ordered) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def histogram(text: str) -> dict[float, float]:
    """Cumulative bucket counts for POST /v1/actions from Prometheus text output."""
    out: dict[float, float] = {}
    for line in text.splitlines():
        if line.startswith("reinly_http_request_duration_seconds_bucket") and ROUTE in line:
            le = re.search(r'le="([^"]+)"', line)
            if le:
                bound = float("inf") if le.group(1) == "+Inf" else float(le.group(1))
                out[bound] = float(line.rsplit(" ", 1)[1])
    return out


def histogram_pct(before: dict[float, float], after: dict[float, float], p: float) -> float:
    bounds = sorted(after)
    counts = [after[b] - before.get(b, 0.0) for b in bounds]
    total = counts[-1] if counts else 0.0
    if total <= 0:
        return float("nan")
    target, prev_bound, prev_count = total * p, 0.0, 0.0
    for bound, count in zip(bounds, counts, strict=True):
        if count >= target:
            if bound == float("inf"):
                return prev_bound * 1000
            share = (target - prev_count) / (count - prev_count) if count > prev_count else 1.0
            return (prev_bound + (bound - prev_bound) * share) * 1000
        prev_bound, prev_count = bound, count
    return float("nan")


async def admin_token(client: httpx.AsyncClient) -> str:
    email = os.environ.get("REINLY_LOAD_ADMIN_EMAIL")
    password = os.environ.get("REINLY_LOAD_ADMIN_PASSWORD")
    if not email or not password:
        raise SystemExit("set REINLY_LOAD_ADMIN_EMAIL and REINLY_LOAD_ADMIN_PASSWORD")
    r = await client.post("/v1/admin/auth/login", json={"email": email, "password": password})
    r.raise_for_status()
    return str(r.json()["access_token"])


async def register(client: httpx.AsyncClient, admin: str, n: int) -> list[tuple[str, str]]:
    agents = []
    stamp = int(time.time())
    for i in range(n):
        r = await client.post(
            "/v1/agents",
            headers={"Authorization": f"Bearer {admin}"},
            json={"name": f"load-{stamp}-{i}", "roles": ["developer"], "tags": ["load-test"]},
        )
        r.raise_for_status()
        body = r.json()
        key = body["api_key"]["api_key"]
        t = await client.post("/v1/auth/token", headers={"Authorization": f"Bearer {key}"})
        t.raise_for_status()
        agents.append((body["agent"]["agent_id"], str(t.json()["access_token"])))
    return agents


async def worker(
    client: httpx.AsyncClient,
    token: str,
    interval: float,
    deadline: float,
    results: Results,
    deny_share: float,
) -> None:
    headers = {"Authorization": f"Bearer {token}"}
    next_at = time.monotonic() + random.random() * interval  # noqa: S311 - load spread
    while True:
        now = time.monotonic()
        if now >= deadline:
            return
        if next_at > now:
            await asyncio.sleep(next_at - now)
        next_at += interval
        action = DENIED if random.random() < deny_share else READ  # noqa: S311
        started = time.perf_counter()
        try:
            r = await client.post(
                "/v1/actions", headers=headers, json={"action": action, "wait_seconds": 0}
            )
        except httpx.HTTPError as exc:
            results.add_error(type(exc).__name__)
            continue
        elapsed = (time.perf_counter() - started) * 1000
        if r.status_code in (200, 202):
            body = r.json()
            results.latencies_ms.append(elapsed)
            results.statuses[body["status"]] = results.statuses.get(body["status"], 0) + 1
            results.action_ids.append(body["action_id"])
        else:
            code = r.json().get("code", str(r.status_code)) if r.content else str(r.status_code)
            results.add_error(f"{r.status_code} {code}")


async def time_to_effect(
    client: httpx.AsyncClient, admin: str, agent_id: str, token: str
) -> float | None:
    """Suspend one agent and poll until it is refused; return seconds."""
    started = time.monotonic()
    r = await client.post(
        f"/v1/agents/{agent_id}/suspend",
        headers={"Authorization": f"Bearer {admin}"},
        json={"reason": "load test: time-to-effect"},
    )
    r.raise_for_status()
    while time.monotonic() - started < 10:
        p = await client.post(
            "/v1/actions",
            headers={"Authorization": f"Bearer {token}"},
            json={"action": READ, "wait_seconds": 0},
        )
        if p.status_code == 403:
            return time.monotonic() - started
        await asyncio.sleep(0.02)
    return None


async def evaluation_times(database_url: str, action_ids: list[str]) -> list[float]:
    import asyncpg  # type: ignore[import-not-found]

    conn = await asyncpg.connect(database_url.replace("postgresql+asyncpg://", "postgresql://"))
    try:
        rows = await conn.fetch(
            "SELECT evaluation_ms FROM reinly.decisions WHERE action_id = ANY($1::text[])",
            action_ids,
        )
    finally:
        await conn.close()
    return [float(r["evaluation_ms"]) for r in rows]


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--agents", type=int, default=20)
    parser.add_argument("--rate", type=float, default=100, help="target proposals per second")
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--deny-share", type=float, default=0.2)
    parser.add_argument("--database-url", default=os.environ.get("REINLY_LOAD_DATABASE_URL"))
    args = parser.parse_args()

    limits = httpx.Limits(max_connections=args.agents + 10, max_keepalive_connections=args.agents)
    async with httpx.AsyncClient(base_url=args.api, timeout=30, limits=limits) as client:
        admin = await admin_token(client)
        agents = await register(client, admin, args.agents + 1)
        probe_id, probe_token = agents.pop()  # the agent that gets suspended mid-run
        before = histogram((await client.get("/metrics")).text)
        results = Results()
        interval = args.agents / args.rate  # each agent's share of the target rate
        deadline = time.monotonic() + args.seconds
        started = time.monotonic()
        load = [
            asyncio.create_task(worker(client, token, interval, deadline, results, args.deny_share))
            for _, token in agents
        ]
        await asyncio.sleep(args.seconds / 2)
        effect = await time_to_effect(client, admin, probe_id, probe_token)
        await asyncio.gather(*load)
        wall = time.monotonic() - started
        after = histogram((await client.get("/metrics")).text)

    lat = results.latencies_ms
    done = len(lat)
    errors = sum(results.errors.values())
    print("## Load test result\n")
    machine = f"{platform.platform()}, {os.cpu_count()} CPUs"
    print(f"- Machine: {machine}, Python {platform.python_version()}")
    print(f"- Agents: {args.agents}, target rate: {args.rate:g}/s, duration: {args.seconds:g} s")
    allowed, denied = 1 - args.deny_share, args.deny_share
    print(f"- Mix: {allowed:.0%} allowed file reads, {denied:.0%} denied writes\n")
    print("| Measure | Result |\n|---|---|")
    print(f"| Decisions completed | {done} ({done / wall:.1f}/s) |")
    print(f"| Errors | {errors} ({(errors / max(1, done + errors)):.2%}) {results.errors or ''} |")
    print(f"| Outcomes | {results.statuses} |")
    print(
        f"| Client round trip p50 / p95 / p99 | {pct(lat, 0.5):.1f} / {pct(lat, 0.95):.1f} / "
        f"{pct(lat, 0.99):.1f} ms |"
    )
    server = [histogram_pct(before, after, p) for p in (0.5, 0.95, 0.99)]
    print(
        "| Server request time p50 / p95 / p99 (histogram) | "
        f"{server[0]:.1f} / {server[1]:.1f} / {server[2]:.1f} ms |"
    )
    if args.database_url and results.action_ids:
        ev = await evaluation_times(args.database_url, results.action_ids)
        print(
            f"| Decision time (policy + risk + decision) p50 / p95 / p99 | {pct(ev, 0.5):.2f} / "
            f"{pct(ev, 0.95):.2f} / {pct(ev, 0.99):.2f} ms (n={len(ev)}, mean "
            f"{statistics.fmean(ev):.2f}) |"
        )
    print(
        "| Kill switch time-to-effect under load | "
        + (f"{effect * 1000:.0f} ms |" if effect is not None else "not effective within 10 s |")
    )
    return 0 if errors == 0 and effect is not None else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
