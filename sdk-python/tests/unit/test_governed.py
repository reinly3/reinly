"""Decorator, context manager and async client (12.1.5, 12.1.6, 12.1.8)."""

from __future__ import annotations

import asyncio

import pytest
from conftest import make_client

from reinly import ActionBlocked, AsyncReinly, GovernanceUnavailable, actions
from reinly.testing import MockReinlyServer


def test_advisory_decorator_runs_only_when_allowed_and_reports(server: MockReinlyServer) -> None:
    client = make_client(server, enforcement="advisory")
    ran: list[str] = []

    @client.governed(lambda path: actions.file_delete("workspace", path))
    def delete(path: str) -> str:
        ran.append(path)
        return f"deleted {path}"

    assert delete("build") == "deleted build"
    assert ran == ["build"]
    assert server.reports[-1]["status"] == "succeeded"
    assert server.proposals[-1]["action"]["context"]["tool_name"].endswith("delete")
    assert server.proposals[-1]["enforcement"] == "advisory"

    server.decide = lambda _a: "deny"
    with pytest.raises(ActionBlocked):
        delete("/")
    assert ran == ["build"]


def test_failures_inside_the_function_are_reported(server: MockReinlyServer) -> None:
    client = make_client(server, enforcement="advisory")

    @client.governed(lambda: actions.terminal(["make"]))
    def build() -> None:
        raise RuntimeError("compiler exploded")

    with pytest.raises(RuntimeError):
        build()
    report = server.reports[-1]
    assert report["status"] == "failed"
    assert "compiler exploded" in report["error_message"]


def test_gateway_decorator_never_runs_the_body(server: MockReinlyServer) -> None:
    client = make_client(server)

    @client.governed(lambda cmd: actions.terminal(shell=cmd), mode="gateway")
    def shell(cmd: str) -> str:
        raise AssertionError("must not run locally")

    status = shell("ls")
    assert getattr(status, "status", None) == "succeeded"


def test_outage_never_runs_the_body(server: MockReinlyServer) -> None:
    client = make_client(server, enforcement="advisory", max_retries=0)
    client.transport.token()
    ran: list[int] = []

    @client.governed(lambda: actions.terminal(["ls"]))
    def tool() -> None:
        ran.append(1)

    server.fail_next(5, 503)
    with pytest.raises(GovernanceUnavailable):
        tool()
    assert ran == []


def test_section_context_manager(server: MockReinlyServer) -> None:
    client = make_client(server, enforcement="advisory")
    with client.section(actions.db_write("app_db", "UPDATE t SET a = 1 WHERE id = 2")) as section:
        section.rows_affected = 1
        section.summary = "updated one row"
    report = server.reports[-1]
    assert (report["status"], report["rows_affected"], report["summary"]) == (
        "succeeded",
        1,
        "updated one row",
    )


def test_async_client(server: MockReinlyServer) -> None:
    async def scenario() -> None:
        client = AsyncReinly(server.url, server.api_key, environment="test", approval_timeout_s=5)
        status = await client.run(actions.terminal(["ls"]))
        assert status.status == "succeeded"

        server.decide = lambda _a: "approval"
        proposal = await client.propose(actions.terminal(["ls"]), wait_seconds=0)
        waiter = asyncio.create_task(client.wait(proposal))
        await asyncio.sleep(0.1)
        server.approve(proposal.action_id)
        assert (await waiter).status == "approved"  # approved; execution is a separate call

        server.decide = lambda _a: "allow"
        ran: list[str] = []

        @client.governed(lambda name: actions.file_read("workspace", name), mode="advisory")
        async def read(name: str) -> str:
            ran.append(name)
            return "content"

        assert await read("a.txt") == "content"
        assert ran == ["a.txt"]
        async with client.section(actions.file_read("workspace", "b")) as section:
            section.summary = "read b"
        assert server.reports[-1]["summary"] == "read b"
        await client.aclose()

    asyncio.run(scenario())
