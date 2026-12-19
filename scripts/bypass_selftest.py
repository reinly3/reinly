#!/usr/bin/env python3
"""Bypass self-test (ADR-0005 layer 2, task 10.3.2). Run it FROM THE AGENT NETWORK.

Every protected resource, and the gateway itself, must be unreachable from where agents
run. The script tries a TCP connection to each one and fails if any succeeds:

    python scripts/bypass_selftest.py postgres:5432 redis:6379 gateway:8100 api.internal:443

Exit code 0 = no direct path found; 1 = at least one resource is reachable (fix the network
rules before calling the deployment "gateway mode"). Only the Governance API should answer.
"""

from __future__ import annotations

import argparse
import socket
import sys


def reachable(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("targets", nargs="+", help="host:port of each protected resource")
    parser.add_argument("--timeout", type=float, default=3.0)
    args = parser.parse_args(argv)
    failures = 0
    for target in args.targets:
        host, _, port = target.rpartition(":")
        if not host or not port.isdigit():
            print(f"skip   {target}: expected host:port")
            continue
        if reachable(host, int(port), args.timeout):
            failures += 1
            print(f"FAIL   {target} is reachable from this network")
        else:
            print(f"ok     {target} is not reachable")
    print("bypass self-test:", "FAILED" if failures else "passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
