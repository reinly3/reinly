"""Adapter conformance suite (12.2.4): behaviour every adapter must have.

Call :func:`check_adapter` from a test with a function that wraps a tool using your
adapter and a function that invokes the wrapped tool the way the framework would. It runs
against :class:`reinly.testing.MockReinlyServer` and raises ``AssertionError`` with the
failed rule. The rules:

1. Allowed (advisory): the tool runs exactly once and the outcome is reported.
2. Blocked: the tool does not run; the framework gets a model-readable refusal.
3. Approval: the call waits for a human; it runs after approval, not after rejection.
4. Gateway mode: the tool's own body never runs; the gateway result is returned.
5. Reinly unavailable: the tool does not run and ``GovernanceUnavailable`` propagates.
6. Kill switch: the tool does not run; the refusal says to stop.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from reinly.actions import Action, terminal
from reinly.client import Reinly
from reinly.config import Enforcement
from reinly.errors import GovernanceUnavailable
from reinly.testing import MockReinlyServer

# wrap(client, tool_function, build, mode) -> wrapped tool
Wrap = Callable[[Reinly, Callable[..., Any], Callable[..., Action], Enforcement], Any]
# invoke(wrapped, arguments) -> ("ok", value) or ("refused", message)
Invoke = Callable[[Any, dict[str, Any]], tuple[str, Any]]


def _client(server: MockReinlyServer, mode: Enforcement) -> Reinly:
    return Reinly(
        server.url,
        server.api_key,
        environment="test",
        enforcement=mode,
        max_retries=0,
        circuit_failure_threshold=50,
        approval_timeout_s=10,
    )


def check_adapter(wrap: Wrap, invoke: Invoke) -> None:
    calls: list[dict[str, Any]] = []

    def tool(command: str) -> str:
        calls.append({"command": command})
        return f"ran {command}"

    def build(command: str) -> Action:
        return terminal(shell=command)

    # 1. allowed
    with MockReinlyServer() as server:
        wrapped = wrap(_client(server, "advisory"), tool, build, "advisory")
        _check(invoke(wrapped, {"command": "ls"}) == ("ok", "ran ls"), "rule 1: allowed call")
        _check(len(calls) == 1, "rule 1: the tool must run exactly once")
        _check(server.reports and server.reports[0]["status"] == "succeeded", "rule 1: report")

    # 2. blocked
    calls.clear()
    with MockReinlyServer(decide=lambda _a: "deny") as server:
        wrapped = wrap(_client(server, "advisory"), tool, build, "advisory")
        kind, message = invoke(wrapped, {"command": "rm -rf /"})
        _check(kind == "refused" and "Do not retry" in str(message), "rule 2: refusal message")
        _check(not calls, "rule 2: a blocked tool must not run")

    # 3. approval (approved, then rejected)
    calls.clear()
    with MockReinlyServer(decide=lambda _a: "approval") as server:
        client = _client(server, "advisory")
        wrapped = wrap(client, tool, build, "advisory")
        _decide_later(server, approve=True)
        _check(invoke(wrapped, {"command": "deploy"}) == ("ok", "ran deploy"), "rule 3: approved")
        _check(len(calls) == 1, "rule 3: runs once after approval")
        calls.clear()
        _decide_later(server, approve=False)
        kind, message = invoke(wrapped, {"command": "deploy"})
        _check(kind == "refused" and not calls, "rule 3: a rejected call must not run")

    # 4. gateway mode
    calls.clear()
    with MockReinlyServer(gateway_result={"stdout": "from gateway"}) as server:
        wrapped = wrap(_client(server, "gateway"), tool, build, "gateway")
        _check(invoke(wrapped, {"command": "ls"}) == ("ok", "from gateway"), "rule 4: result")
        _check(not calls, "rule 4: the tool body must not run in gateway mode")

    # 5. unavailable
    calls.clear()
    with MockReinlyServer() as server:
        client = _client(server, "advisory")
        wrapped = wrap(client, tool, build, "advisory")
        server.fail_next(10, 503)
        try:
            invoke(wrapped, {"command": "ls"})
        except GovernanceUnavailable:
            pass
        else:
            raise AssertionError("rule 5: GovernanceUnavailable must propagate")
        _check(not calls, "rule 5: the tool must not run when Reinly is unavailable")

    # 6. kill switch
    calls.clear()
    with MockReinlyServer() as server:
        server.engage_global()
        wrapped = wrap(_client(server, "advisory"), tool, build, "advisory")
        kind, message = invoke(wrapped, {"command": "ls"})
        _check(kind == "refused" and "stop" in str(message).lower(), "rule 6: stop message")
        _check(not calls, "rule 6: the tool must not run under the kill switch")


def _check(condition: object, rule: str) -> None:
    """Like ``assert``, but never removed by ``python -O``."""
    if not condition:
        raise AssertionError(rule)


def _decide_later(server: MockReinlyServer, *, approve: bool) -> None:
    def worker() -> None:
        for _ in range(200):
            pending = [a for a in server.actions.values() if a["status"] == "pending_approval"]
            if pending:
                action_id = pending[-1]["action_id"]
                server.approve(action_id) if approve else server.reject(action_id, "no")
                return
            time.sleep(0.01)

    threading.Thread(target=worker, daemon=True).start()
