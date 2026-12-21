"""Anthropic tool-use adapter (17.6).

**Your own loop** with the ``anthropic`` client needs no extra::

    tools = ToolUseDispatcher(reinly)
    tools.register("run_shell", run_shell, lambda command: actions.terminal(shell=command))

    response = client.messages.create(model=..., tools=schemas, messages=messages)
    if response.stop_reason == "tool_use":
        messages += [{"role": "assistant", "content": response.content},
                     {"role": "user", "content": tools.tool_results(response.content)}]

A refusal becomes a ``tool_result`` with ``is_error: true`` and a short "do not retry"
message. If Reinly can't decide, the SDK error propagates out of the dispatcher, so your
loop stops.

**The SDK's tool runner** (``client.beta.messages.tool_runner``)::

    @beta_tool
    def run_shell(command: str) -> str: ...

    def as_action(command: str) -> Action:
        return actions.terminal(shell=command)

    safe_shell = govern_beta_tool(reinly, run_shell, as_action)
    runner = client.beta.messages.tool_runner(model=..., tools=[safe_shell], messages=...)

Refusals are raised as the runner's ``ToolError`` (``is_error`` result for the model). The
runner turns any other ``Exception`` into a tool result too, so an outage is raised as
:class:`~reinly.adapters.base.GovernanceHalt`, which ends the runner instead.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from reinly.actions import Action
from reinly.adapters.base import (
    HALT_ERRORS,
    AsyncGovernedTool,
    GovernanceHalt,
    GovernedTool,
    rejection_message,
)
from reinly.client import Reinly
from reinly.config import Enforcement
from reinly.errors import ActionRejected


def _field(item: Any, name: str) -> Any:
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


@dataclass
class _Entry:
    func: Callable[..., Any]
    build: Callable[..., Action]


@dataclass
class ToolUseDispatcher:
    """Runs Claude's ``tool_use`` blocks through Reinly and builds the ``tool_result`` blocks."""

    client: Reinly
    mode: Enforcement | None = None
    timeout: float | None = None
    _tools: dict[str, _Entry] = field(default_factory=dict)

    def register(self, name: str, func: Callable[..., Any], build: Callable[..., Action]) -> None:
        """``build`` gets the tool input as keywords and returns the :class:`Action`."""
        self._tools[name] = _Entry(func, build)

    def run(self, name: str, tool_input: dict[str, Any] | None) -> tuple[Any, bool]:
        """Run one call: ``(content, is_error)``."""
        entry = self._tools.get(name)
        if entry is None:
            return f"Unknown tool {name!r}.", True
        governed = GovernedTool(
            self.client, name, entry.func, entry.build, mode=self.mode, timeout=self.timeout
        )
        try:
            return governed(**(tool_input or {})), False
        except ActionRejected as error:
            return rejection_message(error), True

    def tool_results(self, content: Iterable[Any]) -> list[dict[str, Any]]:
        """``tool_result`` blocks for every ``tool_use`` block in a response's content."""
        results = []
        for block in content:
            if _field(block, "type") != "tool_use":
                continue
            value, is_error = self.run(_field(block, "name"), _field(block, "input"))
            text = value if isinstance(value, str | list) else str(value)
            result: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": _field(block, "id"),
                "content": text,
            }
            if is_error:
                result["is_error"] = True
            results.append(result)
        return results


def govern_beta_tool(
    client: Reinly,
    tool: Any,
    build: Callable[..., Action],
    *,
    mode: Enforcement | None = None,
    timeout: float | None = None,
) -> Any:
    """Wrap a ``@beta_tool`` / ``@beta_async_tool`` for the SDK's tool runner."""
    try:
        from anthropic.lib.tools import BetaAsyncFunctionTool, BetaFunctionTool, ToolError
    except ImportError as error:  # pragma: no cover - exercised without the extra
        raise ImportError(
            'the Anthropic adapter needs anthropic: pip install "reinly[anthropic]"'
        ) from error
    original = tool.func
    name = str(tool.name)
    is_async = inspect.iscoroutinefunction(original)
    description = getattr(tool, "description", None)
    schema = tool.input_schema

    if is_async:
        governed_async = AsyncGovernedTool(
            client, name, original, build, mode=mode, timeout=timeout
        )

        async def acall(**kwargs: Any) -> Any:
            try:
                return await governed_async(**kwargs)
            except ActionRejected as error:
                raise ToolError(rejection_message(error)) from error
            except HALT_ERRORS as error:
                raise GovernanceHalt(error) from error

        return BetaAsyncFunctionTool(acall, name=name, description=description, input_schema=schema)

    governed = GovernedTool(client, name, original, build, mode=mode, timeout=timeout)

    def call(**kwargs: Any) -> Any:
        try:
            return governed(**kwargs)
        except ActionRejected as error:
            raise ToolError(rejection_message(error)) from error
        except HALT_ERRORS as error:
            raise GovernanceHalt(error) from error

    return BetaFunctionTool(call, name=name, description=description, input_schema=schema)
