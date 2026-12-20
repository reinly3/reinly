#!/usr/bin/env python3
"""Gateway load test (task 10.3.5): propose many LOW-risk file reads through the API.

Each proposal is evaluated, gets an execution token and runs on the gateway in one round
trip (02-request-lifecycle.md §4.1), so this measures the whole execute path.

    REINLY_LOAD_AGENT_KEY=rk_live_... python scripts/gateway_load_test.py \\
        --api http://127.0.0.1:8000 --requests 500 --concurrency 20 --path src/app.py

Prints throughput, error count and latency percentiles. Needs ``httpx``. Run it against a
local or staging stack, never production.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import statistics
import sys
import time

import httpx


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--root", default="workspace")
    parser.add_argument("--path", default="README.md")
    args = parser.parse_args()
    key = os.environ.get("REINLY_LOAD_AGENT_KEY")
    if not key:
        print("set REINLY_LOAD_AGENT_KEY to an agent API key", file=sys.stderr)
        return 2
    action = {
        "schema_version": "1.0",
        "type": "file_read",
        "target": {"kind": "file", "root": args.root, "path": args.path},
        "parameters": {},
    }
    latencies: list[float] = []
    statuses: dict[str, int] = {}
    async with httpx.AsyncClient(base_url=args.api, timeout=60) as client:
        token = await client.post("/v1/auth/token", headers={"Authorization": f"Bearer {key}"})
        token.raise_for_status()
        headers = {"Authorization": f"Bearer {token.json()['access_token']}"}
        semaphore = asyncio.Semaphore(args.concurrency)

        async def one() -> None:
            async with semaphore:
                started = time.perf_counter()
                try:
                    response = await client.post("/v1/actions", json={"action": action},
                                                 headers=headers)  # fmt: skip
                    status = response.json().get("status", str(response.status_code))
                except httpx.HTTPError as error:
                    status = type(error).__name__
                latencies.append((time.perf_counter() - started) * 1000)
                statuses[status] = statuses.get(status, 0) + 1

        began = time.perf_counter()
        await asyncio.gather(*(one() for _ in range(args.requests)))
        elapsed = time.perf_counter() - began
    quantiles = statistics.quantiles(latencies, n=100)
    print(f"requests {len(latencies)} in {elapsed:.1f}s = {len(latencies) / elapsed:.1f}/s")
    print(f"statuses {statuses}")
    print(f"latency ms p50 {quantiles[49]:.1f}  p95 {quantiles[94]:.1f}  p99 {quantiles[98]:.1f}")
    return 0 if set(statuses) == {"succeeded"} else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
