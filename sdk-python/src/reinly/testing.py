"""A small in-process fake of the Reinly API for tests (12.1.13).

Use it to test agents and adapters without a real server:

    from reinly import Reinly, actions
    from reinly.testing import MockReinlyServer

    def decide(action):
        return "approval" if action["type"] == "file_delete" else "allow"

    with MockReinlyServer(decide=decide) as server:
        client = Reinly(server.url, server.api_key, environment="test")
        status = client.propose(actions.file_delete("workspace", "build"), wait_seconds=0)
        server.approve(status.action_id)
        ...

It speaks the same JSON as the real API for the agent endpoints (token exchange, propose,
long-poll, execute, cancel, result, /v1/agents/me, /v1/usage) and has hooks to approve,
reject, expire, suspend, stop everything and inject failures. It is a test double: no
policy engine, no risk scoring, no security.
"""

from __future__ import annotations

import itertools
import json
import re
import ssl
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

Verdict = str  # "allow" | "deny" | "approval" | "flagged" | "prohibited_pattern" | "no_permission"
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _fake_id(prefix: str, n: int) -> str:
    digits = "".join(CROCKFORD[(n >> (5 * i)) & 31] for i in range(26))[::-1]
    return f"{prefix}_{digits}"


class MockReinlyServer:
    def __init__(
        self,
        *,
        api_key: str = "rk_test_" + "x" * 43,
        decide: Callable[[dict[str, Any]], Verdict] | None = None,
        gateway_result: dict[str, Any] | None = None,
        gateway_enabled: bool = True,
        token_ttl_s: int = 900,
        tls: ssl.SSLContext | None = None,
    ) -> None:
        self.api_key = api_key
        self.decide = decide or (lambda _action: "allow")
        self.gateway_result = gateway_result or {"stdout": "ok\n", "exit_code": 0}
        self.gateway_enabled = gateway_enabled
        self.execution_status = "succeeded"
        self.token_ttl_s = token_ttl_s
        self.agent_id = _fake_id("agt", 1)
        self.agent_status = "active"
        self.global_stop = False
        self.actions: dict[str, dict[str, Any]] = {}
        self.proposals: list[dict[str, Any]] = []
        self.reports: list[dict[str, Any]] = []
        self.usage: list[dict[str, Any]] = []
        self.requests: list[tuple[str, str]] = []
        self._ids = itertools.count(1)
        self._tokens: set[str] = set()
        self._idempotency: dict[str, str] = {}
        self._fail: list[tuple[int, str]] = []
        self._expire_tokens = False
        self._changed = threading.Condition()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._tls = tls
        if tls is not None:  # HTTPS, and mutual TLS if the context requires client certs
            self._server.socket = tls.wrap_socket(self._server.socket, server_side=True)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    # ------------------------------------------------------------ lifecycle

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        if self._tls is not None:
            return f"https://localhost:{port}"
        return f"http://{host!s}:{port}"

    def start(self) -> MockReinlyServer:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self) -> MockReinlyServer:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # ------------------------------------------------------------ test controls

    def fail_next(
        self, count: int = 1, status: int = 503, code: str = "GOVERNANCE_UNAVAILABLE"
    ) -> None:
        """The next ``count`` requests (any endpoint) answer ``status`` with problem ``code``."""
        self._fail.extend([(status, code)] * count)

    def expire_tokens(self) -> None:
        """Every issued token is refused once with AUTH_TOKEN_EXPIRED."""
        self._expire_tokens = True

    def approve(self, action_id: str) -> None:
        def change(action: dict[str, Any]) -> None:
            approval = action["approval"]
            approval["approvals_received"] += 1
            if approval["approvals_received"] >= approval["required_approvals"]:
                approval["status"] = "approved"
                action["status"] = "approved"
                if action.get("auto_execute") and action["enforcement_mode"] == "gateway":
                    self._execute(action)

        self._update(action_id, change)

    def reject(self, action_id: str, reason: str = "not now") -> None:
        def change(action: dict[str, Any]) -> None:
            action["approval"].update(status="rejected", reason=reason)
            action.update(status="rejected", reason_code="APPROVAL_REJECTED")

        self._update(action_id, change)

    def expire(self, action_id: str) -> None:
        def change(action: dict[str, Any]) -> None:
            action["approval"]["status"] = "expired"
            action.update(status="rejected", reason_code="APPROVAL_EXPIRED")

        self._update(action_id, change)

    def suspend(self) -> None:
        self.agent_status = "suspended"

    def resume(self) -> None:
        self.agent_status = "active"

    def engage_global(self) -> None:
        self.global_stop = True

    def release_global(self) -> None:
        self.global_stop = False

    def last_action(self) -> dict[str, Any]:
        return list(self.actions.values())[-1]

    # ------------------------------------------------------------ behaviour

    def _update(self, action_id: str, change: Callable[[dict[str, Any]], None]) -> None:
        with self._changed:
            change(self.actions[action_id])
            self._changed.notify_all()

    def _execute(self, action: dict[str, Any]) -> None:
        started = _now()
        status = self.execution_status
        action["status"] = "succeeded" if status == "succeeded" else "failed"
        action["reason_code"] = (
            None
            if status == "succeeded"
            else {
                "failed": "EXECUTION_FAILED",
                "timeout": "EXECUTION_TIMEOUT",
                "rejected": "GATEWAY_REJECTED",
            }.get(status, "EXECUTION_FAILED")
        )
        action["result"] = {
            "source": "gateway",
            "status": "succeeded" if status == "succeeded" else "failed",
            "started_at": started,
            "finished_at": _now(),
            "duration_ms": 1,
            **self.gateway_result,
        }

    def _propose(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        key = body.get("idempotency_key")
        if key and key in self._idempotency:
            existing = self.actions[self._idempotency[key]]
            return (202 if existing["status"] == "pending_approval" else 200), self._public(
                existing
            )
        action = body.get("action")
        if not isinstance(action, dict) or action.get("schema_version") != "1.0":
            return 422, self._problem(422, "VALIDATION_ERROR", "invalid action envelope")
        self.proposals.append(body)
        action_id = _fake_id("act", next(self._ids))
        record: dict[str, Any] = {
            "action_id": action_id,
            "status": "proposed",
            "reason_code": None,
            "action_hash": "sha256:"
            + format(hash(json.dumps(action, sort_keys=True)) & (2**256 - 1), "064x"),
            "enforcement_mode": body.get("enforcement", "gateway"),
            "received_at": _now(),
            "decision": None,
            "approval": None,
            "result": None,
            "auto_execute": bool(body.get("auto_execute_on_approval")),
            "payload": action,
        }
        self.actions[action_id] = record
        if key:
            self._idempotency[key] = action_id
        if self.global_stop or self.agent_status != "active":
            code = "KILL_SWITCH_ACTIVE" if self.global_stop else "AGENT_SUSPENDED"
            record.update(status="blocked", reason_code=code)
            problem = self._problem(403, code, "stopped")
            problem["action_id"] = action_id
            return 403, problem
        verdict = self.decide(action)
        outcome, category, reason = {
            "allow": ("allow", "LOW", None),
            "approval": ("require_approval", "MEDIUM", None),
            "flagged": ("require_flagged_approval", "HIGH", None),
            "deny": ("deny", "PROHIBITED", "POLICY_DENIED"),
            "prohibited_pattern": ("deny", "PROHIBITED", "PROHIBITED_PATTERN"),
            "no_permission": ("deny", "PROHIBITED", "NO_PERMISSION"),
        }.get(verdict, ("deny", "PROHIBITED", "GOVERNANCE_ERROR"))
        record["decision"] = {
            "outcome": outcome,
            "category": category,
            "risk_score": {"LOW": 10, "MEDIUM": 45, "HIGH": 80}.get(category, 100),
            "reason_code": reason,
            "message": f"mock decision: {verdict}",
            "matched_rules": [],
        }
        if outcome == "deny":
            record.update(status="blocked", reason_code=reason)
        elif outcome == "allow":
            record["status"] = "approved"
            if record["enforcement_mode"] == "gateway" and self.gateway_enabled:
                self._execute(record)
        else:
            record["status"] = "pending_approval"
            record["approval"] = {
                "approval_id": _fake_id("apr", next(self._ids)),
                "status": "pending",
                "flagged": outcome == "require_flagged_approval",
                "required_approvals": 1,
                "approvals_received": 0,
                "expires_at": _now(),
                "reason": None,
            }
        status = 202 if record["status"] == "pending_approval" else 200
        return status, self._public(record)

    @staticmethod
    def _public(record: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in record.items() if k not in ("auto_execute", "payload")}

    @staticmethod
    def _problem(status: int, code: str, detail: str) -> dict[str, Any]:
        return {
            "type": f"https://reinly.dev/errors/{code.lower().replace('_', '-')}",
            "title": code,
            "status": status,
            "code": code,
            "detail": detail,
            "request_id": "req_mock",
        }

    def _route(
        self,
        method: str,
        path: str,
        query: dict[str, list[str]],
        headers: dict[str, str],
        body: Any,
    ) -> tuple[int, Any]:
        self.requests.append((method, path))
        if self._fail:
            status, code = self._fail.pop(0)
            return status, self._problem(status, code, "injected failure")
        auth = headers.get("authorization", "")
        if method == "POST" and path == "/v1/auth/token":
            if auth != f"Bearer {self.api_key}":
                return 401, self._problem(401, "AUTH_INVALID_CREDENTIALS", "bad API key")
            if self.agent_status == "deactivated":
                return 403, self._problem(403, "AGENT_DEACTIVATED", "deactivated")
            token = f"tok-{next(self._ids)}"
            self._tokens.add(token)
            return 200, {
                "access_token": token,
                "token_type": "Bearer",
                "expires_in": self.token_ttl_s,
                "agent_id": self.agent_id,
            }
        token = auth.removeprefix("Bearer ")
        if self._expire_tokens and token in self._tokens:
            self._tokens.discard(token)
            if not self._tokens:
                self._expire_tokens = False
            return 401, self._problem(401, "AUTH_TOKEN_EXPIRED", "token expired")
        if token not in self._tokens:
            return 401, self._problem(401, "AUTH_INVALID_CREDENTIALS", "unknown token")
        if method == "GET" and path == "/v1/agents/me":
            if self.agent_status != "active" and not self.global_stop:
                return 403, self._problem(403, "AGENT_SUSPENDED", "suspended")
            return 200, {
                "agent_id": self.agent_id,
                "name": "mock-agent",
                "status": self.agent_status,
                "enforcement_mode": "gateway",
                "global_kill_switch_engaged": self.global_stop,
                "roles": [],
            }
        if method == "POST" and path == "/v1/actions":
            with self._changed:
                return self._propose(body if isinstance(body, dict) else {})
        if method == "POST" and path == "/v1/usage":
            records = body.get("records", [])
            self.usage.extend(records)
            return 202, {"accepted": len(records), "unpriced": 0}
        match = re.fullmatch(r"/v1/actions/(act_[0-9A-Z]{26})(/execute|/cancel|/result)?", path)
        if not match or match.group(1) not in self.actions:
            return 404, self._problem(404, "NOT_FOUND", "not found")
        action = self.actions[match.group(1)]
        verb = match.group(2)
        if method == "GET" and verb is None:
            wait = min(30, int((query.get("wait_seconds") or ["0"])[0]))
            with self._changed:
                before = action["status"]
                deadline = time.monotonic() + wait
                while action["status"] == before and before in ("pending_approval", "executing"):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._changed.wait(remaining)
            return 200, self._public(action)
        with self._changed:
            if verb == "/execute":
                if self.agent_status != "active" or self.global_stop:
                    return 403, self._problem(403, "AGENT_SUSPENDED", "suspended")
                if action["status"] == "approved" and action["enforcement_mode"] == "gateway":
                    if not self.gateway_enabled:
                        return 503, self._problem(503, "GOVERNANCE_UNAVAILABLE", "no gateway")
                    self._execute(action)
                elif action["status"] not in ("succeeded", "failed", "executing"):
                    return 409, self._problem(409, "ACTION_NOT_EXECUTABLE", action["status"])
            elif verb == "/cancel":
                if action["status"] in ("pending_approval", "approved", "proposed"):
                    action.update(status="cancelled", reason_code="CANCELLED_BY_AGENT")
            elif verb == "/result":
                if action["status"] != "approved" or action["enforcement_mode"] != "advisory":
                    return 409, self._problem(409, "ACTION_NOT_EXECUTABLE", action["status"])
                self.reports.append({"action_id": action["action_id"], **body})
                status = body.get("status")
                action["status"] = (
                    "succeeded"
                    if status == "succeeded"
                    else ("cancelled" if status == "cancelled" else "failed")
                )
                action["result"] = {"source": "agent", **body}
            self._changed.notify_all()
        return 200, self._public(action)

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: Any) -> None:  # keep test output quiet
                return

            def _serve(self, method: str) -> None:
                parts = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = None
                headers = {k.lower(): v for k, v in self.headers.items()}
                status, payload = server._route(
                    method, parts.path, parse_qs(parts.query), headers, body
                )
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Request-ID", "req_mock")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                self._serve("GET")

            def do_POST(self) -> None:
                self._serve("POST")

        return Handler
