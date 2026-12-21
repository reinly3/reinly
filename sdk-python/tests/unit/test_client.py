"""Client behaviour against the mock server (12.1.2-12.1.11)."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from conftest import make_client

from reinly import (
    ActionBlocked,
    ActionRejected,
    AgentSuspended,
    ApprovalRejected,
    ApprovalTimeout,
    AuthenticationError,
    ExecutionFailed,
    GovernanceUnavailable,
    InvalidAction,
    KillSwitchActive,
    Reinly,
    actions,
    register_agent,
)
from reinly.testing import MockReinlyServer

LS = actions.terminal(["ls"])


def later(seconds: float, func: Any, *args: Any) -> None:
    timer = threading.Timer(seconds, func, args)
    timer.daemon = True
    timer.start()


def pending_id(server: MockReinlyServer) -> str:
    for _ in range(500):
        pending = [a for a in server.actions.values() if a["status"] == "pending_approval"]
        if pending:
            return str(pending[-1]["action_id"])
        time.sleep(0.01)
    raise AssertionError("no pending action")


def test_propose_sends_a_valid_envelope_with_an_idempotency_key(
    client: Reinly, server: MockReinlyServer
) -> None:
    status = client.propose(LS)
    assert status.status == "succeeded"
    sent = server.proposals[-1]
    assert sent["action"]["type"] == "terminal_exec"
    assert sent["action"]["context"]["sdk_version"].startswith("reinly-python/")
    assert len(sent["idempotency_key"]) >= 8
    assert sent["enforcement"] == "gateway"


def test_run_returns_the_gateway_result(client: Reinly) -> None:
    status = client.run(LS)
    assert status.status == "succeeded"
    assert status.result is not None and status.result["stdout"] == "ok\n"


def test_run_executes_an_approved_action(server: MockReinlyServer) -> None:
    server.gateway_enabled = False  # allowed actions stop at approved
    client = make_client(server)
    first = client.propose(LS)
    assert first.status == "approved"
    server.gateway_enabled = True
    assert client.execute(first.action_id).status == "succeeded"


def test_blocked_actions_raise_with_the_reason(server: MockReinlyServer) -> None:
    server.decide = lambda _a: "deny"
    client = make_client(server)
    with pytest.raises(ActionBlocked) as raised:
        client.authorize(LS)
    assert raised.value.code == "POLICY_DENIED"
    assert raised.value.action_id
    assert isinstance(raised.value, ActionRejected)
    status = client.propose(LS)  # propose itself never raises for governance outcomes
    assert status.status == "blocked"


def test_blocking_wait_for_approval(server: MockReinlyServer) -> None:
    server.decide = lambda _a: "approval"
    client = make_client(server, enforcement="advisory")
    updates: list[str] = []
    later(0.2, lambda: server.approve(pending_id(server)))
    status = client.authorize(LS, on_update=lambda s: updates.append(s.status))
    assert status.status == "approved"
    assert updates[0] == "pending_approval"


def test_rejection_and_expiry_raise(server: MockReinlyServer) -> None:
    server.decide = lambda _a: "approval"
    client = make_client(server)
    later(0.1, lambda: server.reject(pending_id(server), "not during the freeze"))
    with pytest.raises(ApprovalRejected) as rejected:
        client.authorize(LS)
    assert rejected.value.approver_reason == "not during the freeze"
    later(0.1, lambda: server.expire(pending_id(server)))
    with pytest.raises(ApprovalTimeout):
        client.authorize(LS)


def test_local_wait_timeout(server: MockReinlyServer) -> None:
    server.decide = lambda _a: "approval"
    client = make_client(server)
    with pytest.raises(ApprovalTimeout, match="local wait"):
        client.authorize(LS, timeout=1)


def test_callback_mode(server: MockReinlyServer) -> None:
    server.decide = lambda _a: "approval"
    client = make_client(server)
    status = client.propose(LS, wait_seconds=0)
    done = threading.Event()
    seen: list[Any] = []

    def on_decision(result: Any, error: BaseException | None) -> None:
        seen.append((result, error))
        done.set()

    client.wait_in_background(status, on_decision)
    server.approve(status.action_id)
    assert done.wait(5)
    result, error = seen[0]
    assert error is None and result.status == "approved"


def test_execution_failures_raise_execution_errors(server: MockReinlyServer) -> None:
    server.execution_status = "failed"
    client = make_client(server)
    with pytest.raises(ExecutionFailed) as raised:
        client.run(LS)
    assert raised.value.result is not None


def test_suspended_and_killed_agents(server: MockReinlyServer) -> None:
    client = make_client(server)
    server.suspend()
    with pytest.raises(AgentSuspended) as suspended:
        client.propose(LS)
    assert suspended.value.action_id  # the attempt was still logged
    server.resume()
    server.engage_global()
    with pytest.raises(KillSwitchActive):
        client.run(LS)


def test_kill_switch_watcher_fails_fast_locally(server: MockReinlyServer) -> None:
    client = make_client(server)
    server.engage_global()
    assert client.refresh_kill_switch() == "KILL_SWITCH_ACTIVE"
    before = len(server.requests)
    with pytest.raises(KillSwitchActive):
        client.propose(LS)
    assert len(server.requests) == before  # refused without calling the API
    server.release_global()
    assert client.refresh_kill_switch() is None
    client.watch_kill_switch(interval_s=0.05)
    server.suspend()
    for _ in range(100):
        if client._stopped:
            break
        time.sleep(0.02)
    assert client._stopped == "AGENT_SUSPENDED"
    client.close()


# ------------------------------------------------------------------ fail closed (12.1.10, 12.1.11)


def test_unreachable_api_fails_closed() -> None:
    client = Reinly(
        "http://127.0.0.1:9",
        "rk_test_" + "x" * 43,
        environment="test",
        max_retries=1,
        backoff_base=0.001,
        connect_timeout=0.5,
        read_timeout=0.5,
    )
    with pytest.raises(GovernanceUnavailable, match="not made"):
        client.run(LS)


def test_retries_then_succeeds(server: MockReinlyServer) -> None:
    client = make_client(server, max_retries=3)
    client.transport.token()
    server.fail_next(2, 503)
    assert client.run(LS).status == "succeeded"
    assert len(server.proposals) == 1  # retried proposals are not duplicated


def test_retries_are_bounded_and_circuit_opens(server: MockReinlyServer) -> None:
    client = make_client(server, max_retries=2, circuit_failure_threshold=3, circuit_reset_s=60)
    client.transport.token()
    server.fail_next(100, 503)
    with pytest.raises(GovernanceUnavailable):
        client.propose(LS)
    requests = len(server.requests)
    with pytest.raises(GovernanceUnavailable, match="circuit open"):
        client.propose(LS)
    assert len(server.requests) == requests  # no request while the circuit is open
    assert client.transport.breaker.is_open


def test_non_idempotent_calls_are_not_retried(server: MockReinlyServer) -> None:
    server.decide = lambda _a: "allow"
    client = make_client(server, enforcement="advisory", max_retries=3)
    status = client.propose(LS)
    server.fail_next(1, 503)
    with pytest.raises(GovernanceUnavailable):
        client.report(status.action_id, "succeeded", started_at="2026-01-01T00:00:00+00:00")
    assert server.requests[-1] == ("POST", f"/v1/actions/{status.action_id}/result")


def test_dev_fast_fail_skips_retries(server: MockReinlyServer) -> None:
    client = make_client(
        server, environment="local", on_unavailable="raise_only_in_dev", max_retries=5
    )
    client.transport.token()
    server.fail_next(5, 503)
    before = len(server.requests)
    with pytest.raises(GovernanceUnavailable):
        client.propose(LS)
    assert len(server.requests) == before + 1


def test_tokens_are_refreshed_once(server: MockReinlyServer) -> None:
    client = make_client(server)
    client.run(LS)
    server.expire_tokens()
    assert client.run(LS).status == "succeeded"


def test_bad_api_key() -> None:
    with MockReinlyServer() as server:
        client = Reinly(server.url, "rk_test_wrong", environment="test")
        with pytest.raises(AuthenticationError):
            client.run(LS)


def test_invalid_action_from_server(server: MockReinlyServer, client: Reinly) -> None:
    def bad(_a: Any) -> str:
        return "allow"

    server.decide = bad
    original = server._propose
    server._propose = lambda body: (422, server._problem(422, "VALIDATION_ERROR", "bad"))  # type: ignore[method-assign]
    try:
        with pytest.raises(InvalidAction):
            client.propose(LS)
    finally:
        server._propose = original  # type: ignore[method-assign]


def test_usage_is_buffered_offline_and_flushed(server: MockReinlyServer, client: Reinly) -> None:
    client.usage.record("openai", "gpt-x", 100, 20)
    client.transport.token()
    server.fail_next(1, 503)  # usage posts are not retried: one failure, then the next flush
    with pytest.raises(GovernanceUnavailable):
        client.usage.flush()
    assert len(client.usage) == 1  # kept for later
    assert client.usage.flush() == 1
    assert server.usage[0]["input_tokens"] == 100
    small = client.usage
    small.max_records = 2
    for i in range(3):
        small.record("p", "m", i, 0)
    assert len(small) == 2 and small.dropped == 1


def test_a_usage_batch_the_server_refuses_is_dropped_not_retried(
    server: MockReinlyServer, client: Reinly
) -> None:
    client.transport.token()
    client.usage.record("openai", "gpt-x", 1, 1)
    client.usage.record("openai", "gpt-x", 2, 2)
    server.fail_next(1, 422, "VALIDATION_ERROR")  # e.g. linked to another agent's action
    assert client.usage.flush() == 0
    assert len(client.usage) == 0  # not put back: it would block every later record
    assert client.usage.rejected == 2
    client.usage.record("openai", "gpt-x", 3, 3)
    assert client.usage.flush() == 1
    assert [r["input_tokens"] for r in server.usage] == [3]


def test_register_agent_helper() -> None:
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen: dict[str, Any] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None:
            return

        def do_POST(self) -> None:
            seen["auth"] = self.headers["Authorization"]
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            data = json.dumps(
                {"agent": {"agent_id": "agt_1"}, "api_key": {"api_key": "rk_test_new"}}
            ).encode()
            self.send_response(201)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        agent, key = register_agent(
            f"http://127.0.0.1:{httpd.server_address[1]}",
            "admin-token",
            "my-agent",
            roles=["developer"],
        )
    finally:
        httpd.shutdown()
    assert agent == {"agent_id": "agt_1"} and key == "rk_test_new"
    assert seen["auth"] == "Bearer admin-token"
    assert seen["body"] == {
        "name": "my-agent",
        "enforcement_mode": "gateway",
        "roles": ["developer"],
    }
