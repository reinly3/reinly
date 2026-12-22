"""Slack approvals (17.9) and SIEM export of the audit log (17.10), end to end.

Slack is an ``httpx.MockTransport`` that records calls; button presses are signed the way
Slack signs them. The SIEM destinations are a mock HTTPS endpoint and a real TCP/UDP syslog
listener on localhost.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import hmac
import json
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.approvals.models import ApprovalDecision
from reinly_server.audit.chain import seal_all
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.integrations.siem import export_once, syslog_message
from reinly_server.integrations.slack import notify_slack, signature, verify_request
from reinly_server.risk.config import default_content

from .auth_helpers import (
    World,
    api_client,
    assert_matches,
    assert_problem,
    bearer,
    login,
    make_world,
    run_db,
    settings_for_test,
)

SIGNING = "fake-slack-signing-" + "secret-not-real"
FAKE_BOT = "xoxb-" + "fake-not-a-token"
FAKE_SIEM = "fake-siem-" + "secret-not-real"
WRONG = "wrong-" + "secret"
CHANNEL = "C0FAKE00001"


@dataclass
class FakeSlack:
    """Records Web API calls; maps Slack user IDs to profile e-mails."""

    emails: dict[str, str] = field(default_factory=dict)
    calls: list[tuple[str, Any]] = field(default_factory=list)
    responses: list[Any] = field(default_factory=list)
    down: bool = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://hooks.slack.com/"):
            self.responses.append(json.loads(request.content))
            return httpx.Response(200, text="ok")
        method = url.rsplit("/", 1)[-1]
        if self.down:
            return httpx.Response(503)
        if request.headers.get("content-type", "").startswith("application/json"):
            body: Any = json.loads(request.content)
        else:
            body = dict(httpx.QueryParams(request.content.decode()))
        self.calls.append((method, body))
        if method == "chat.postMessage":
            return httpx.Response(
                200, json={"ok": True, "channel": body["channel"], "ts": f"{len(self.calls)}.0001"}
            )
        if method == "chat.update":
            return httpx.Response(200, json={"ok": True})
        if method == "users.info":
            email = self.emails.get(body["user"])
            if email is None:
                return httpx.Response(200, json={"ok": False, "error": "user_not_found"})
            return httpx.Response(
                200, json={"ok": True, "user": {"id": body["user"], "profile": {"email": email}}}
            )
        return httpx.Response(200, json={"ok": False, "error": "unknown_method"})


@dataclass
class Setup:
    client: TestClient
    world: World
    slack: FakeSlack
    admin: dict[str, str]
    container: Any


@pytest.fixture
def setup() -> Iterator[Setup]:
    world = make_world()
    settings = settings_for_test(
        slack_bot_token=FAKE_BOT,
        slack_signing_secret=SIGNING,
        slack_channel=CHANNEL,
        slack_tenant_id=world.tenant_id,
        slack_api_url="https://slack.invalid/api",
        slack_notify_interval_ms=600_000,
        dashboard_url="https://dash.example.test",
    )
    slack = FakeSlack()
    with api_client(settings) as client:
        container = client.app.state.container  # type: ignore[attr-defined]
        container.integrations_http = httpx.AsyncClient(
            transport=httpx.MockTransport(slack.handler)
        )
        admin = bearer(login(client, world.users["superadmin"])["access_token"])
        yield Setup(client, world, slack, admin, container)


def pending_approval(s: Setup, points: int = 40) -> dict[str, Any]:
    """A gateway file_read that needs approval (MEDIUM at 40 points, flagged HIGH at 80)."""
    current = s.client.get("/v1/risk/config", headers=s.admin).json()["version"]
    content = copy.deepcopy(default_content())
    content["spec"]["base_by_type"]["file_read"] = points
    r = s.client.put(
        "/v1/risk/config",
        json={"content": content, "change_note": "test"},
        headers={**s.admin, "If-Match": f'"{current}"'},
    )
    assert r.status_code == 200, r.text
    created = s.client.post(
        "/v1/agents", json={"name": s.world.name(), "roles": ["developer"]}, headers=s.admin
    ).json()
    token = s.client.post("/v1/auth/token", headers=bearer(created["api_key"]["api_key"])).json()[
        "access_token"
    ]
    action = {
        "schema_version": "1.0",
        "type": "file_read",
        "target": {"kind": "file", "root": "workspace", "path": "src/app.py"},
        "parameters": {},
    }
    body = s.client.post("/v1/actions", json={"action": action}, headers=bearer(token)).json()
    assert body["status"] == "pending_approval", body
    return body


def notify(s: Setup) -> int:
    """One notifier pass on the app's own event loop (its database pool lives there)."""
    portal = s.client.portal  # type: ignore[attr-defined]
    return int(portal.call(notify_slack, s.container))


def press(
    s: Setup,
    action_id: str,
    approval_id: str,
    slack_user: str,
    *,
    secret: str = SIGNING,
    timestamp: int | None = None,
) -> httpx.Response:
    payload = {
        "type": "block_actions",
        "user": {"id": slack_user},
        "response_url": "https://hooks.slack.com/actions/T000/1/fake",
        "actions": [{"action_id": action_id, "value": approval_id}],
    }
    body = urlencode({"payload": json.dumps(payload)}).encode()
    ts = str(timestamp if timestamp is not None else int(time.time()))
    return s.client.post(
        "/v1/integrations/slack/interactions",
        content=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Slack-Request-Timestamp": ts,
            "X-Slack-Signature": signature(secret, ts, body),
        },
    )


def votes(approval_id: str) -> list[tuple[str, str]]:
    async def work(session: AsyncSession) -> list[tuple[str, str]]:
        rows = await session.execute(
            select(ApprovalDecision.user_id, ApprovalDecision.vote).where(
                ApprovalDecision.approval_id == approval_id
            )
        )
        return [(u, v) for u, v in rows.all()]

    return run_db(work)


# ------------------------------------------------------------------ Slack


def test_signature_check() -> None:
    body = b"payload=%7B%7D"
    now = 1_700_000_000
    good = signature(SIGNING, str(now), body)
    assert verify_request(SIGNING, str(now), body, good, now=now)
    assert not verify_request(SIGNING, str(now), body + b"x", good, now=now)
    assert not verify_request("other-secret", str(now), body, good, now=now)
    assert not verify_request(SIGNING, str(now), body, good, now=now + 301)  # replayed later
    assert not verify_request(SIGNING, None, body, good, now=now)
    assert not verify_request(SIGNING, "abc", body, good, now=now)


def test_pending_approvals_are_posted_once_without_parameters(setup: Setup) -> None:
    s = setup
    body = pending_approval(s)
    approval_id = body["approval"]["approval_id"]
    assert notify(s) == 1
    assert notify(s) == 0  # posted once
    method, message = s.slack.calls[0]
    assert method == "chat.postMessage"
    assert message["channel"] == CHANNEL
    text = json.dumps(message["blocks"])
    assert "src/app.py" in text
    assert "MEDIUM" in text
    buttons = message["blocks"][-1]["elements"]
    assert [b["action_id"] for b in buttons] == ["reinly_approve", "reinly_reject", "reinly_open"]
    assert buttons[0]["value"] == approval_id
    assert buttons[2]["url"] == f"https://dash.example.test/approvals/{approval_id}"


def test_flagged_approvals_have_no_approve_button(setup: Setup) -> None:
    s = setup
    body = pending_approval(s, points=80)
    notify(s)
    buttons = s.slack.calls[0][1]["blocks"][-1]["elements"]
    assert "reinly_approve" not in [b["action_id"] for b in buttons]
    # A crafted approve press is still refused: the confirmation phrase is required
    approver = s.world.users["approver"]
    s.slack.emails["U_ANA"] = approver.email
    assert press(s, "reinly_approve", body["approval"]["approval_id"], "U_ANA").status_code == 200
    assert votes(body["approval"]["approval_id"]) == []
    assert "Not recorded" in s.slack.responses[-1]["text"]


def test_an_approver_approves_from_slack_and_the_message_is_updated(setup: Setup) -> None:
    s = setup
    body = pending_approval(s)
    approval_id = body["approval"]["approval_id"]
    notify(s)
    approver = s.world.users["approver"]
    s.slack.emails["U_ANA"] = approver.email
    response = press(s, "reinly_approve", approval_id, "U_ANA")
    assert response.status_code == 200
    assert votes(approval_id) == [(approver.user_id, "approve")]
    assert s.slack.responses[-1] == {
        "response_type": "ephemeral",
        "replace_original": False,
        "text": "Approved.",
    }
    update = [c for c in s.slack.calls if c[0] == "chat.update"]
    assert update
    assert "*Approved*" in json.dumps(update[0][1]["blocks"])
    status = s.client.get(f"/v1/approvals/{approval_id}", headers=s.admin).json()
    assert status["status"] in ("approved", "consumed")
    assert status["votes"][0]["reason"] == "Approved in Slack"
    # A second press doesn't vote twice
    press(s, "reinly_approve", approval_id, "U_ANA")
    assert len(votes(approval_id)) == 1


def test_reject_from_slack(setup: Setup) -> None:
    s = setup
    body = pending_approval(s)
    approval_id = body["approval"]["approval_id"]
    s.slack.emails["U_ANA"] = s.world.users["approver"].email
    press(s, "reinly_reject", approval_id, "U_ANA")
    assert votes(approval_id) == [(s.world.users["approver"].user_id, "reject")]
    action = s.client.get(f"/v1/actions/{body['action_id']}", headers=s.admin).json()
    assert (action["status"], action["reason_code"]) == ("rejected", "APPROVAL_REJECTED")


@pytest.mark.parametrize(
    ("who", "why"),
    [
        ("auditor", "only approvers"),
        ("stranger@example.test", "don't have an active Reinly account"),
        (None, "couldn't look up"),
    ],
)
def test_people_who_may_not_decide_are_refused(setup: Setup, who: str | None, why: str) -> None:
    s = setup
    body = pending_approval(s)
    approval_id = body["approval"]["approval_id"]
    if who == "auditor":
        s.slack.emails["U_X"] = s.world.users["auditor"].email
    elif who is not None:
        s.slack.emails["U_X"] = who
    press(s, "reinly_approve", approval_id, "U_X")
    assert votes(approval_id) == []
    assert why in s.slack.responses[-1]["text"]


def test_users_of_another_tenant_are_refused(setup: Setup) -> None:
    s = setup
    other = make_world()
    body = pending_approval(s)
    s.slack.emails["U_OTHER"] = other.users["approver"].email
    press(s, "reinly_approve", body["approval"]["approval_id"], "U_OTHER")
    assert votes(body["approval"]["approval_id"]) == []


def test_unsigned_or_stale_presses_are_refused(setup: Setup) -> None:
    s = setup
    body = pending_approval(s)
    approval_id = body["approval"]["approval_id"]
    s.slack.emails["U_ANA"] = s.world.users["approver"].email
    assert_problem(
        press(s, "reinly_approve", approval_id, "U_ANA", secret=WRONG),
        401,
        "AUTH_INVALID_CREDENTIALS",
    )
    old = int(time.time()) - 600
    assert_problem(
        press(s, "reinly_approve", approval_id, "U_ANA", timestamp=old),
        401,
        "AUTH_INVALID_CREDENTIALS",
    )
    assert votes(approval_id) == []


def test_slack_outage_records_nothing(setup: Setup) -> None:
    s = setup
    body = pending_approval(s)
    s.slack.down = True
    assert notify(s) == 0
    s.slack.emails["U_ANA"] = s.world.users["approver"].email
    press(s, "reinly_approve", body["approval"]["approval_id"], "U_ANA")
    assert votes(body["approval"]["approval_id"]) == []
    s.slack.down = False
    assert notify(s) == 1  # posted on the next pass


def test_slack_is_off_unless_fully_configured() -> None:
    with api_client(settings_for_test()) as client:
        assert_problem(
            client.post("/v1/integrations/slack/interactions", content=b"x"), 404, "NOT_FOUND"
        )
    with pytest.raises(ValueError, match="Slack needs"):
        settings_for_test(slack_bot_token=FAKE_BOT)


def test_integration_status_is_superadmin_only(setup: Setup) -> None:
    s = setup
    status = s.client.get("/v1/integrations/status", headers=s.admin)
    assert_matches("IntegrationStatus", status)
    assert status.json()["slack"] == {"enabled": True, "channel": CHANNEL}
    approver = bearer(login(s.client, s.world.users["approver"])["access_token"])
    assert_problem(s.client.get("/v1/integrations/status", headers=approver), 403, "FORBIDDEN")


# ------------------------------------------------------------------ SIEM


def seal() -> None:
    settings = settings_for_test()

    async def run() -> None:
        engine = create_engine(settings)
        try:
            from reinly_server.core.container import Container

            container = Container(settings)
            await seal_all(
                create_session_factory(engine),
                container.checkpoint_signer,
                batch=10_000,
                checkpoint_interval_s=3600,
            )
        finally:
            await engine.dispose()

    asyncio.run(run())


def run_export(settings: Any, client: httpx.AsyncClient | None = None) -> dict[str, int]:
    async def run() -> dict[str, int]:
        engine = create_engine(settings)
        try:
            return await export_once(create_session_factory(engine), settings, client)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def reset_cursor(name: str) -> None:
    from sqlalchemy import delete, func

    from reinly_server.audit.models import AuditLog
    from reinly_server.integrations.models import ExportCursor

    async def work(session: AsyncSession) -> None:
        await session.execute(delete(ExportCursor).where(ExportCursor.name == name))
        top = await session.scalar(select(func.max(AuditLog.id)))
        session.add(ExportCursor(name=name, last_id=int(top or 0)))

    run_db(work)


def test_siem_http_export_is_signed_ordered_and_moves_on_only_after_success() -> None:
    world = make_world()
    reset_cursor("siem-http")
    with api_client(settings_for_test()) as client:  # produce some audit entries
        login(client, world.users["superadmin"])
        login(client, world.users["approver"])
    seal()
    settings = settings_for_test(
        siem_http_url="https://siem.example.test/ingest",
        siem_http_secret=FAKE_SIEM,
        siem_http_authorization="Splunk fake-hec-token",
    )
    received: list[httpx.Request] = []
    failing = {"on": True}

    def handler(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(503 if failing["on"] else 200)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    assert run_export(settings, client) == {}  # failed: cursor stays
    failing["on"] = False
    sent = run_export(settings, client)["siem-http"]
    assert sent >= 2
    first, second = received[0], received[1]
    assert first.content == second.content  # the same batch again after the failure
    request = received[-1]
    assert request.headers["X-Reinly-Event"] == "audit.batch"
    assert request.headers["Authorization"] == "Splunk fake-hec-token"
    expected = hmac.new(
        FAKE_SIEM.encode(),
        request.headers["X-Reinly-Timestamp"].encode() + b"." + request.content,
        hashlib.sha256,
    ).hexdigest()
    assert request.headers["X-Reinly-Signature"] == f"sha256={expected}"
    entries = json.loads(request.content)["entries"]
    ids = [e["id"] for e in entries]
    assert ids == sorted(ids)
    mine = [e for e in entries if e["tenant_id"] == world.tenant_id]
    assert {e["event_type"] for e in mine} >= {"auth.login_succeeded"}
    assert all(e["hash"] and e["chain_index"] is not None for e in entries)  # sealed only
    assert run_export(settings, client)["siem-http"] == 0  # nothing new


def test_siem_export_stops_before_unsealed_entries() -> None:
    world = make_world()
    reset_cursor("siem-http")
    # The app's own sealer is off here, so the new entries stay unsealed until seal() below.
    with api_client(settings_for_test(audit_sealer_enabled=False)) as client:
        login(client, world.users["superadmin"])  # not sealed yet
    settings = settings_for_test(
        siem_http_url="https://siem.example.test/ingest",
        siem_http_secret=FAKE_SIEM,
    )
    seen: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.extend(json.loads(request.content)["entries"])
        return httpx.Response(200)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    run_export(settings, client)
    assert all(e["hash"] for e in seen)
    assert not [e for e in seen if e["tenant_id"] == world.tenant_id]
    seal()
    run_export(settings, client)
    assert [e for e in seen if e["tenant_id"] == world.tenant_id]


class SyslogListener:
    def __init__(self, protocol: str) -> None:
        self.protocol = protocol
        kind = socket.SOCK_DGRAM if protocol == "udp" else socket.SOCK_STREAM
        self.sock = socket.socket(socket.AF_INET, kind)
        self.sock.bind(("127.0.0.1", 0))
        if protocol == "tcp":
            self.sock.listen()
        self.port = self.sock.getsockname()[1]
        self.data = b""
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self) -> None:
        self.sock.settimeout(10)
        try:
            if self.protocol == "udp":
                while True:
                    chunk, _ = self.sock.recvfrom(65536)
                    self.data += chunk + b"\n"
            conn, _ = self.sock.accept()
            with conn:
                while chunk := conn.recv(65536):
                    self.data += chunk
        except OSError:
            pass


@pytest.mark.parametrize("protocol", ["tcp", "udp"])
def test_syslog_export(protocol: str) -> None:
    world = make_world()
    reset_cursor("siem-syslog")
    with api_client(settings_for_test()) as client:
        login(client, world.users["superadmin"])
    seal()
    listener = SyslogListener(protocol)
    settings = settings_for_test(
        siem_syslog_address=f"127.0.0.1:{listener.port}", siem_syslog_protocol=protocol
    )
    assert run_export(settings)["siem-syslog"] >= 1
    deadline = time.time() + 5
    while world.tenant_id.encode() not in listener.data and time.time() < deadline:
        time.sleep(0.05)
    text = listener.data.decode()
    assert world.tenant_id in text
    line = next(part for part in text.split("<") if world.tenant_id in part)
    assert line.split(">", 1)[1].startswith("1 ")  # RFC 5424 version
    assert " reinly - auth.login_succeeded - {" in line
    if protocol == "tcp":
        assert text.split(" ", 1)[0].isdigit()  # octet-counted framing


def test_syslog_message_format() -> None:
    entry = {
        "id": 1,
        "occurred_at": "2026-12-21T10:00:00+00:00",
        "event_type": "action.blocked",
        "tenant_id": "ten_x",
        "data": {},
    }
    message = syslog_message(entry, "host1").decode()
    assert message.startswith(
        "<84>1 2026-12-21T10:00:00+00:00 host1 reinly - action.blocked - {"
    )  # authpriv.warning
    assert json.loads(message.split(" - ", 2)[2])["id"] == 1


def test_siem_settings_are_checked() -> None:
    with pytest.raises(ValueError, match="SIEM_HTTP_SECRET"):
        settings_for_test(siem_http_url="https://siem.example.test")
    with pytest.raises(ValueError, match="SYSLOG_PROTOCOL"):
        settings_for_test(
            env="production", siem_syslog_address="siem:514", siem_syslog_protocol="udp"
        )
