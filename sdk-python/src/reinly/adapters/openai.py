"""OpenAI adapters (17.5): the Agents SDK, and plain function calling.

**Agents SDK** (``pip install "reinly[openai-agents]"``)::

    from agents import Agent, function_tool
    from reinly.adapters.openai import govern_function_tool

    @function_tool
    def run_shell(command: str) -> str: ...

    safe_shell = govern_function_tool(reinly, run_shell,
                                      lambda command: actions.terminal(shell=command))
    agent = Agent(name="ops", tools=[safe_shell])

A refusal is returned to the model as the tool output. If Reinly can't decide, the SDK
error is raised from the tool, which makes ``Runner.run`` fail: the Agents SDK only turns
errors into model-visible messages for tools built with ``function_tool``'s failure handler,
and the governed tool is built without one.

**Function calling** with the ``openai`` client (Chat Completions or Responses) needs no
extra: register your functions with :class:`FunctionCallDispatcher` and hand it the model's
tool calls::

    tools = FunctionCallDispatcher(reinly)
    tools.register("run_shell", run_shell, lambda command: actions.terminal(shell=command))

    response = client.chat.completions.create(model=..., messages=messages, tools=schemas)
    calls = response.choices[0].message.tool_calls or []
    messages += [response.choices[0].message, *tools.chat_messages(calls)]

    # Responses API:
    items = tools.responses_items(response.output)

Refusals become the tool's output (a short "do not retry" message). If Reinly can't decide,
the SDK error propagates out of the dispatcher: your loop stops rather than sending the
model an error it might work around.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from reinly.actions import Action
from reinly.adapters.base import AsyncGovernedTool, GovernedTool, rejection_message
from reinly.client import Reinly
from reinly.config import Enforcement
from reinly.errors import ActionRejected


def _require_agents() -> Any:
    try:
        import agents
    except ImportError as error:  # pragma: no cover - exercised without the extra
        raise ImportError(
            'the OpenAI Agents adapter needs openai-agents: pip install "reinly[openai-agents]"'
        ) from error
    return agents


def govern_function_tool(
    client: Reinly,
    tool: Any,
    build: Callable[..., Action],
    *,
    mode: Enforcement | None = None,
    timeout: float | None = None,
) -> Any:
    """Wrap an Agents SDK ``FunctionTool``. Name, description and JSON schema are kept."""
    agents = _require_agents()

    async def on_invoke_tool(context: Any, arguments: str) -> Any:
        parsed = json.loads(arguments or "{}")

        async def run_original(**_kwargs: Any) -> Any:
            return await tool.on_invoke_tool(context, arguments)

        governed = AsyncGovernedTool(
            client, tool.name, run_original, build, mode=mode, timeout=timeout
        )
        try:
            return await governed(**parsed)
        except ActionRejected as error:
            return rejection_message(error)

    return agents.FunctionTool(
        name=tool.name,
        description=tool.description,
        params_json_schema=tool.params_json_schema,
        on_invoke_tool=on_invoke_tool,
        strict_json_schema=tool.strict_json_schema,
        is_enabled=tool.is_enabled,
    )


def _field(item: Any, name: str) -> Any:
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, default=str)
    except (TypeError, ValueError):
        return str(value)


@dataclass
class _Entry:
    func: Callable[..., Any]
    build: Callable[..., Action]


@dataclass
class FunctionCallDispatcher:
    """Runs the model's function calls through Reinly (no framework needed)."""

    client: Reinly
    mode: Enforcement | None = None
    timeout: float | None = None
    _tools: dict[str, _Entry] = field(default_factory=dict)

    def register(self, name: str, func: Callable[..., Any], build: Callable[..., Action]) -> None:
        """``build`` gets the call's arguments as keywords and returns the :class:`Action`."""
        self._tools[name] = _Entry(func, build)

    def call(self, name: str, arguments: str | dict[str, Any] | None) -> str:
        """Run one call. Returns the text to send back to the model."""
        entry = self._tools.get(name)
        if entry is None:
            return f"Unknown tool {name!r}."
        kwargs = json.loads(arguments or "{}") if isinstance(arguments, str) else (arguments or {})
        governed = GovernedTool(
            self.client, name, entry.func, entry.build, mode=self.mode, timeout=self.timeout
        )
        try:
            return _as_text(governed(**kwargs))
        except ActionRejected as error:
            return rejection_message(error)

    def chat_messages(self, tool_calls: Iterable[Any]) -> list[dict[str, Any]]:
        """``role: tool`` messages for Chat Completions ``tool_calls``."""
        out = []
        for call in tool_calls:
            function = _field(call, "function")
            content = self.call(_field(function, "name"), _field(function, "arguments"))
            out.append({"role": "tool", "tool_call_id": _field(call, "id"), "content": content})
        return out

    def responses_items(self, output: Iterable[Any]) -> list[dict[str, Any]]:
        """``function_call_output`` items for the Responses API's ``function_call`` items."""
        out = []
        for item in output:
            if _field(item, "type") != "function_call":
                continue
            result = self.call(_field(item, "name"), _field(item, "arguments"))
            out.append(
                {
                    "type": "function_call_output",
                    "call_id": _field(item, "call_id"),
                    "output": result,
                }
            )
        return out
