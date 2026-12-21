"""AutoGen adapter against the real framework (17.3, 17.4)."""

from __future__ import annotations

import asyncio
import importlib.util
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("autogen_core")

from autogen_core import CancellationToken, FunctionCall
from autogen_core.models import CreateResult, RequestUsage
from autogen_core.tools import FunctionTool, StaticWorkbench

from reinly import Reinly, actions
from reinly.actions import Action
from reinly.adapters.autogen import (
    HALT_MESSAGE,
    AutoGenAdapter,
    GovernanceUnavailableToolError,
    ToolRefused,
    govern_tool,
    halt_termination,
    was_halted,
)
from reinly.adapters.conformance import check_adapter
from reinly.testing import MockReinlyServer

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "autogen_agent" / "agent.py"


def wrap(client: Reinly, func: Callable[..., Any], build: Callable[..., Action], mode: Any) -> Any:
    async def shell(command: str) -> str:
        """Run a shell command."""
        return str(func(command=command))

    return govern_tool(
        client, FunctionTool(shell, description="Run a shell command."), build, mode=mode
    )


def invoke(wrapped: Any, arguments: dict[str, Any]) -> tuple[str, Any]:
    """Call the tool the way AssistantAgent does. An outage reaches the conformance suite as
    the SDK error it carries (the workbench would show the model HALT_MESSAGE)."""
    try:
        value = asyncio.run(wrapped.run_json(arguments, CancellationToken()))
    except GovernanceUnavailableToolError as stop:
        raise stop.error from stop
    except ToolRefused as refused:
        return "refused", str(refused)
    return "ok", wrapped.return_value_as_string(value)


def test_refusals_and_outages_reach_the_model_as_tool_errors() -> None:
    ran: list[str] = []
    with MockReinlyServer(decide=lambda _a: "deny") as server:
        client = Reinly(server.url, server.api_key, environment="test", enforcement="advisory")
        tool = wrap(
            client,
            lambda command: ran.append(command),
            lambda command: actions.terminal(shell=command),
            "advisory",
        )
        result = asyncio.run(StaticWorkbench([tool]).call_tool(tool.name, {"command": "rm"}))
        assert result.is_error and "Do not retry" in result.to_text()
    with MockReinlyServer() as server:
        client = Reinly(
            server.url, server.api_key, environment="test", enforcement="advisory", max_retries=0
        )
        tool = wrap(
            client,
            lambda command: ran.append(command),
            lambda command: actions.terminal(shell=command),
            "advisory",
        )
        server.fail_next(50, 503)
        result = asyncio.run(StaticWorkbench([tool]).call_tool(tool.name, {"command": "rm"}))
        assert result.is_error and HALT_MESSAGE in result.to_text()
    assert ran == []


def test_autogen_adapter_conforms() -> None:
    check_adapter(wrap, invoke)


def test_plain_functions_keep_their_schema() -> None:
    def deploy(service: str, version: str) -> str:
        """Deploy a service."""
        return f"{service}@{version}"

    with MockReinlyServer() as server:
        client = Reinly(server.url, server.api_key, environment="test", enforcement="advisory")
        governed = AutoGenAdapter(client).wrap(
            deploy, lambda service, version: actions.terminal(shell=f"deploy {service} {version}")
        )
        assert governed.name == "deploy"
        assert governed.description == "Deploy a service."
        assert governed.schema["parameters"] == FunctionTool(deploy, "x").schema["parameters"]
        result = asyncio.run(
            StaticWorkbench([governed]).call_tool("deploy", {"service": "api", "version": "2"})
        )
        assert result.to_text() == "api@2"


def load_example() -> Any:
    spec = importlib.util.spec_from_file_location("autogen_example", EXAMPLE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def replay(*completions: Any) -> Any:
    from autogen_core.models import ModelFamily, ModelInfo
    from autogen_ext.models.replay import ReplayChatCompletionClient

    info = ModelInfo(
        vision=False,
        function_calling=True,
        json_output=False,
        family=ModelFamily.UNKNOWN,
        structured_output=False,
    )
    return ReplayChatCompletionClient(list(completions), model_info=info)


def calls(*items: tuple[str, str]) -> CreateResult:
    return CreateResult(
        finish_reason="function_calls",
        content=[FunctionCall(id=f"c{i}", name=n, arguments=a) for i, (n, a) in enumerate(items)],
        usage=RequestUsage(prompt_tokens=10, completion_tokens=5),
        cached=False,
    )


def test_example_agent_runs_allowed_tools_and_reports_refusals(tmp_path: Path) -> None:
    example = load_example()
    (tmp_path / "NOTES.md").write_text("v1.2: ready\n")
    (tmp_path / "old.log").write_text("x\n")
    model = replay(
        calls(("read_file", '{"path": "NOTES.md"}'), ("delete_path", '{"path": "old.log"}')),
        "Read the notes; the delete was blocked.",
    )
    deny = lambda a: "deny" if a["type"] == "file_delete" else "allow"  # noqa: E731
    with MockReinlyServer(decide=deny) as server:
        reinly = Reinly(server.url, server.api_key, environment="test", enforcement="advisory")
        result = asyncio.run(example.build_agent(reinly, model, tmp_path).run(task="tidy up"))
    outputs = {
        r.name: r for m in result.messages if m.type == "ToolCallExecutionEvent" for r in m.content
    }
    assert (
        outputs["read_file"].content.strip() == "v1.2: ready" and not outputs["read_file"].is_error
    )
    assert outputs["delete_path"].is_error
    assert "Do not retry" in outputs["delete_path"].content
    assert (tmp_path / "old.log").exists()


def test_example_agent_stops_when_reinly_is_down(tmp_path: Path) -> None:
    example = load_example()
    (tmp_path / "old.log").write_text("x\n")
    model = replay(calls(("delete_path", '{"path": "old.log"}')), "done")
    with MockReinlyServer() as server:
        reinly = Reinly(
            server.url, server.api_key, environment="test", enforcement="advisory", max_retries=0
        )
        server.fail_next(50, 503)
        result = asyncio.run(
            asyncio.wait_for(example.build_agent(reinly, model, tmp_path).run(task="tidy up"), 20)
        )
    assert was_halted(result)
    assert (tmp_path / "old.log").exists()


def test_halt_termination_ends_a_team(tmp_path: Path) -> None:
    from autogen_agentchat.conditions import MaxMessageTermination
    from autogen_agentchat.teams import RoundRobinGroupChat

    example = load_example()
    (tmp_path / "old.log").write_text("x\n")
    # Without the halt condition the team would keep asking the model (it has 5 more turns).
    model = replay(calls(("delete_path", '{"path": "old.log"}')), *["try again"] * 5)
    with MockReinlyServer() as server:
        reinly = Reinly(
            server.url, server.api_key, environment="test", enforcement="advisory", max_retries=0
        )
        server.fail_next(500, 503)
        team = RoundRobinGroupChat(
            [example.build_agent(reinly, model, tmp_path)],
            termination_condition=MaxMessageTermination(20) | halt_termination(),
        )
        result = asyncio.run(asyncio.wait_for(team.run(task="tidy up"), 20))
    assert result.stop_reason is not None and "Reinly" in result.stop_reason
    assert (tmp_path / "old.log").exists()
