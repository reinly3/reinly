"""The request transaction is committed before the response is sent (fail closed).

Regression test: with FastAPI's default request scope the commit ran after the response,
so a failed commit was answered with success and clients could see uncommitted state.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy.exc import OperationalError

from reinly_server.core.container import Container
from reinly_server.core.deps import SessionDep
from reinly_server.core.errors import install_error_handlers


class FakeSession:
    def __init__(self, log: list[str], fail: bool) -> None:
        self.log, self.fail = log, fail

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def commit(self) -> None:
        await asyncio.sleep(0.05)
        if self.fail:
            raise OperationalError("COMMIT", {}, Exception("connection lost"))
        self.log.append("commit")

    async def rollback(self) -> None:
        self.log.append("rollback")


def app_with(log: list[str], fail: bool) -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)
    container: Any = Container.__new__(Container)
    container.session_factory = lambda: FakeSession(log, fail)
    app.state.container = container

    @app.post("/write")
    async def write(session: SessionDep) -> dict[str, str]:
        log.append("handler")
        return {"ok": "yes"}

    return app


class LoggingTransport(httpx.ASGITransport):
    """Records when the response *start* message leaves the app."""

    def __init__(self, app: FastAPI, log: list[str]) -> None:
        async def wrapped(scope: Any, receive: Any, send: Any) -> None:
            async def logging_send(message: Any) -> None:
                if message["type"] == "http.response.start":
                    log.append(f"response {message['status']}")
                await send(message)

            await app(scope, receive, logging_send)

        super().__init__(app=wrapped)


def call(fail: bool) -> tuple[int, list[str]]:
    log: list[str] = []

    async def run() -> int:
        transport = LoggingTransport(app_with(log, fail), log)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            return (await client.post("/write")).status_code

    return asyncio.run(run()), log


def test_commit_happens_before_the_response() -> None:
    status, log = call(fail=False)
    assert status == 200
    assert log == ["handler", "commit", "response 200"]


def test_a_failed_commit_is_never_answered_with_success() -> None:
    status, log = call(fail=True)
    assert status == 503
    assert "response 200" not in log
    assert log[-1] == "response 503"
