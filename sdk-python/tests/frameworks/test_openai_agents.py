"""OpenAI Agents SDK adapter against the real framework (17.5), with a scripted model."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

pytest.importorskip("agents")

from agents import Agent, FunctionTool, Runner, function_tool
from agents.items import ModelResponse
from agents.models.interface import Model
from agents.tool_context import ToolContext
from agents.usage import Usage
from openai.types.responses import (
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)

from reinly import GovernanceUnavailable, Reinly, actions
from reinly.actions import Action
from reinly.adapters.conformance import check_adapter
from reinly.adapters.openai import govern_function_tool
from reinly.testing import MockReinlyServer


def wrap(client: Reinly, func: Callable[..., Any], build: Callable[..., Action], mode: Any) -> Any:
    @function_tool
    def shell(command: str) -> str:
        """Run a shell command."""
        return str(func(command=command))

    return govern_function_tool(client, shell, build, mode=mode)


def invoke(wrapped: FunctionTool, arguments: dict[str, Any]) -> tuple[str, Any]:
    text = json.dumps(arguments)
    context = ToolContext(
        context=None, tool_name=wrapped.name, tool_call_id="c1", tool_arguments=text
    )
    result = asyncio.run(wrapped.on_invoke_tool(context, text))
    return ("refused", result) if "not retry" in str(result).lower() else ("ok", result)


def test_openai_agents_adapter_conforms() -> None:
    check_adapter(wrap, invoke)


class ScriptedModel(Model):
    def __init__(self, outputs: list[list[Any]]) -> None:
        self.outputs = outputs
        self.inputs: list[Any] = []

    async def get_response(
        self, system_instructions: Any, input: Any, *args: Any, **kwargs: Any
    ) -> ModelResponse:
        self.inputs.append(input)
        return ModelResponse(output=self.outputs.pop(0), usage=Usage(), response_id=None)

    def stream_response(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        raise NotImplementedError


def call(name: str, arguments: dict[str, Any]) -> ResponseFunctionToolCall:
    return ResponseFunctionToolCall(
        type="function_call",
        call_id="call_1",
        name=name,
        arguments=json.dumps(arguments),
        id="fc_1",
    )


def say(text: str) -> ResponseOutputMessage:
    return ResponseOutputMessage(
        id="m1",
        type="message",
        role="assistant",
        status="completed",
        content=[ResponseOutputText(type="output_text", text=text, annotations=[])],
    )


def agent(reinly: Reinly, model: ScriptedModel, ran: list[str]) -> Agent[Any]:
    @function_tool
    def delete_path(path: str) -> str:
        """Delete a file."""
        ran.append(path)
        return "deleted"

    safe = govern_function_tool(reinly, delete_path, lambda path: actions.file_delete("ws", path))
    return Agent(name="ops", instructions="tidy up", tools=[safe], model=model)


def test_runner_shows_refusals_to_the_model() -> None:
    ran: list[str] = []
    model = ScriptedModel([[call("delete_path", {"path": "old.log"})], [say("blocked, stopping")]])
    with MockReinlyServer(decide=lambda _a: "deny") as server:
        reinly = Reinly(server.url, server.api_key, environment="test", enforcement="advisory")
        result = asyncio.run(Runner.run(agent(reinly, model, ran), "go"))
    assert result.final_output == "blocked, stopping"
    assert ran == []
    assert "Do not retry" in json.dumps(model.inputs[-1], default=str)


def test_runner_fails_when_reinly_is_down() -> None:
    ran: list[str] = []
    model = ScriptedModel(
        [[call("delete_path", {"path": "old.log"})], [say("tried something else")]]
    )
    with MockReinlyServer() as server:
        reinly = Reinly(
            server.url, server.api_key, environment="test", enforcement="advisory", max_retries=0
        )
        server.fail_next(50, 503)
        with pytest.raises(Exception) as caught:  # noqa: PT011 - the Runner may wrap it
            asyncio.run(asyncio.wait_for(Runner.run(agent(reinly, model, ran), "go"), 20))
    chain, error = [], caught.value
    while error is not None:
        chain.append(error)
        error = error.__cause__ or error.__context__
    assert any(isinstance(e, GovernanceUnavailable) for e in chain)
    assert ran == []
    assert len(model.inputs) == 1  # the model was never asked again
