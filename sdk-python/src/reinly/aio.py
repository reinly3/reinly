"""Asyncio client (12.1.8): the same API as :class:`~reinly.client.Reinly`, awaitable.

Requests run in worker threads (``asyncio.to_thread``), so the SDK stays dependency-free
and never blocks the event loop. Approval waits are long-polls that yield to the loop.

    reinly = AsyncReinly.from_env()
    status = await reinly.run(actions.db_query("app_db", "SELECT 1"))

    @reinly.governed(lambda path: actions.file_read("workspace", path), mode="advisory")
    async def read(path: str) -> str: ...
"""

from __future__ import annotations

import asyncio
import functools
import inspect
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, ParamSpec, TypeVar

from reinly.actions import Action
from reinly.client import Reinly, Section, raise_for_outcome
from reinly.config import Enforcement, ReinlyConfig
from reinly.errors import ExecutionTimeout
from reinly.models import ActionStatus

P = ParamSpec("P")
R = TypeVar("R")


class AsyncReinly:
    def __init__(self, *args: Any, config: ReinlyConfig | None = None, **options: Any) -> None:
        self.sync = Reinly(*args, config=config, **options)
        self.config = self.sync.config

    @classmethod
    def from_env(cls, **options: Any) -> AsyncReinly:
        return cls(config=ReinlyConfig.from_env(**options))

    async def propose(self, action: Action, **kwargs: Any) -> ActionStatus:
        return await asyncio.to_thread(functools.partial(self.sync.propose, action, **kwargs))

    async def get(self, action_id: str, *, wait_seconds: int = 0) -> ActionStatus:
        return await asyncio.to_thread(self.sync.get, action_id, wait_seconds=wait_seconds)

    async def wait(
        self,
        action: ActionStatus | str,
        *,
        timeout: float | None = None,
        on_update: Callable[[ActionStatus], Any] | None = None,
    ) -> ActionStatus:
        """Long-poll until authorised or finished, without blocking the event loop."""
        status = action if isinstance(action, ActionStatus) else await self.get(action)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (
            timeout if timeout is not None else self.config.approval_timeout_s
        )
        while status.is_waiting:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            status = await self.get(status.action_id, wait_seconds=int(min(30, max(1, remaining))))
            if on_update is not None:
                outcome = on_update(status)
                if inspect.isawaitable(outcome):
                    await outcome
        return status

    async def execute(self, action_id: str) -> ActionStatus:
        return await asyncio.to_thread(self.sync.execute, action_id)

    async def cancel(self, action_id: str) -> ActionStatus:
        return await asyncio.to_thread(self.sync.cancel, action_id)

    async def report(self, action_id: str, status: Any, **kwargs: Any) -> ActionStatus:
        return await asyncio.to_thread(
            functools.partial(self.sync.report, action_id, status, **kwargs)
        )

    async def me(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.sync.me)

    async def authorize(
        self,
        action: Action,
        *,
        enforcement: Enforcement | None = None,
        timeout: float | None = None,
        auto_execute_on_approval: bool = False,
    ) -> ActionStatus:
        status = await self.propose(
            action, enforcement=enforcement, auto_execute_on_approval=auto_execute_on_approval
        )
        return raise_for_outcome(await self.wait(status, timeout=timeout))

    async def run(self, action: Action, *, timeout: float | None = None) -> ActionStatus:
        status = await self.authorize(action, enforcement="gateway", timeout=timeout)
        if status.status == "approved":
            status = await self.execute(status.action_id)
        if status.status == "executing":
            status = await self.wait(status, timeout=timeout)
            if status.status == "executing":
                raise ExecutionTimeout(
                    "still executing when the local wait ended",
                    action_id=status.action_id,
                    payload=status.raw,
                )
        return raise_for_outcome(status)

    @asynccontextmanager
    async def section(
        self, action: Action, *, timeout: float | None = None
    ) -> AsyncIterator[Section]:
        status = await self.authorize(action, enforcement="advisory", timeout=timeout)
        section = Section(status)
        try:
            yield section
        except BaseException as error:
            await asyncio.to_thread(
                self.sync._report_quietly,
                section,
                "failed",
                error_message=f"{type(error).__name__}: {error}",
            )
            raise
        await asyncio.to_thread(self.sync._report_quietly, section, "succeeded")

    def governed(
        self,
        build: Callable[..., Action],
        *,
        mode: Enforcement | None = None,
        timeout: float | None = None,
    ) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R | ActionStatus]]]:
        """Async version of :meth:`Reinly.governed`, for ``async def`` tools."""
        chosen = mode or self.config.enforcement

        def decorate(func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R | ActionStatus]]:
            @functools.wraps(func)
            async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R | ActionStatus:
                action = build(*args, **kwargs).with_context(tool_name=func.__qualname__)
                if chosen == "gateway":
                    return await self.run(action, timeout=timeout)
                async with self.section(action, timeout=timeout) as section:
                    result = await func(*args, **kwargs)
                    section.summary = section.summary or f"{func.__qualname__} returned"
                    return result

            wrapper.__reinly_governed__ = True  # type: ignore[attr-defined]
            return wrapper

        return decorate

    async def aclose(self) -> None:
        await asyncio.to_thread(self.sync.close)

    async def __aenter__(self) -> AsyncReinly:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()
