"""Framework-free function-calling dispatchers for OpenAI and Anthropic (17.5, 17.6)."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from reinly import GovernanceUnavailable, Reinly, actions
from reinly.actions import Action
from reinly.adapters.anthropic import ToolUseDispatcher
from reinly.adapters.conformance import check_adapter
from reinly.adapters.openai import FunctionCallDispatcher
from reinly.testing import MockReinlyServer


def refused(text: Any) -> bool:
    return "not retry" in str(text).lower()


def test_openai_dispatcher_conforms() -> None:
    def wrap(
        client: Reinly, func: Callable[..., Any], build: Callable[..., Action], mode: Any
    ) -> Any:
        dispatcher = FunctionCallDispatcher(client, mode=mode)
        dispatcher.register("shell", func, build)
        return dispatcher

    def invoke(wrapped: Any, arguments: dict[str, Any]) -> tuple[str, Any]:
        text = wrapped.call("shell", arguments)
        return ("refused", text) if refused(text) else ("ok", text)

    check_adapter(wrap, invoke)


def test_anthropic_dispatcher_conforms() -> None:
    def wrap(
        client: Reinly, func: Callable[..., Any], build: Callable[..., Action], mode: Any
    ) -> Any:
        dispatcher = ToolUseDispatcher(client, mode=mode)
        dispatcher.register("shell", func, build)
        return dispatcher

    def invoke(wrapped: Any, arguments: dict[str, Any]) -> tuple[str, Any]:
        value, is_error = wrapped.run("shell", arguments)
        return ("refused", value) if is_error else ("ok", value)

    check_adapter(wrap, invoke)


def server_and_client(**kwargs: Any) -> tuple[MockReinlyServer, Reinly]:
    server = MockReinlyServer(**kwargs).start()
    return server, Reinly(
        server.url, server.api_key, environment="test", enforcement="advisory", max_retries=0
    )


def deny_deletes(action: dict[str, Any]) -> Any:
    return "deny" if action["type"] == "file_delete" else "allow"


def test_openai_chat_and_responses_shapes() -> None:
    server, client = server_and_client(decide=deny_deletes)
    try:
        tools = FunctionCallDispatcher(client)
        tools.register(
            "read",
            lambda path: {"text": f"contents of {path}"},
            lambda path: actions.file_read("ws", path),
        )
        tools.register(
            "delete", lambda path: "deleted", lambda path: actions.file_delete("ws", path)
        )
        chat = tools.chat_messages(
            [
                SimpleNamespace(
                    id="c1", function=SimpleNamespace(name="read", arguments='{"path": "a"}')
                ),
                {"id": "c2", "function": {"name": "delete", "arguments": '{"path": "a"}'}},
                {"id": "c3", "function": {"name": "nope", "arguments": "{}"}},
            ]
        )
        assert chat[0] == {
            "role": "tool",
            "tool_call_id": "c1",
            "content": '{"text": "contents of a"}',
        }
        assert chat[1]["tool_call_id"] == "c2" and refused(chat[1]["content"])
        assert chat[2]["content"] == "Unknown tool 'nope'."
        items = tools.responses_items(
            [
                {"type": "message", "content": []},
                {
                    "type": "function_call",
                    "call_id": "fc1",
                    "name": "delete",
                    "arguments": '{"path": "b"}',
                },
            ]
        )
        assert len(items) == 1
        assert items[0]["type"] == "function_call_output" and items[0]["call_id"] == "fc1"
        assert refused(items[0]["output"])
    finally:
        server.stop()


def test_anthropic_tool_results_shape() -> None:
    server, client = server_and_client(decide=deny_deletes)
    try:
        tools = ToolUseDispatcher(client)
        tools.register(
            "read", lambda path: f"contents of {path}", lambda path: actions.file_read("ws", path)
        )
        tools.register(
            "delete", lambda path: "deleted", lambda path: actions.file_delete("ws", path)
        )
        results = tools.tool_results(
            [
                {"type": "text", "text": "let me look"},
                SimpleNamespace(type="tool_use", id="t1", name="read", input={"path": "a"}),
                {"type": "tool_use", "id": "t2", "name": "delete", "input": {"path": "a"}},
            ]
        )
        assert results[0] == {
            "type": "tool_result",
            "tool_use_id": "t1",
            "content": "contents of a",
        }
        assert results[1]["is_error"] is True and refused(results[1]["content"])
    finally:
        server.stop()


@pytest.mark.parametrize("kind", ["openai", "anthropic"])
def test_outage_propagates_and_nothing_runs(kind: str) -> None:
    ran: list[str] = []
    server, client = server_and_client()
    try:
        server.fail_next(50, 503)
        if kind == "openai":
            dispatcher: Any = FunctionCallDispatcher(client)
            dispatcher.register("delete", ran.append, lambda path: actions.file_delete("ws", path))
            with pytest.raises(GovernanceUnavailable):
                dispatcher.chat_messages(
                    [{"id": "c", "function": {"name": "delete", "arguments": '{"path": "x"}'}}]
                )
        else:
            dispatcher = ToolUseDispatcher(client)
            dispatcher.register("delete", ran.append, lambda path: actions.file_delete("ws", path))
            with pytest.raises(GovernanceUnavailable):
                dispatcher.tool_results(
                    [{"type": "tool_use", "id": "t", "name": "delete", "input": {"path": "x"}}]
                )
    finally:
        server.stop()
    assert ran == []


def test_examples_build_working_dispatchers(tmp_path: Any) -> None:
    """The no-framework examples' tool wiring works offline (their model calls need keys)."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "examples" / "openai_function_calling.py"
    spec = importlib.util.spec_from_file_location("openai_example", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (tmp_path / "NOTES.md").write_text("hi\n")
    (tmp_path / "old.log").write_text("x\n")
    server, client = server_and_client(decide=deny_deletes)
    try:
        tools = module.tools_for(client, tmp_path)
        out = tools.chat_messages(
            [
                {"id": "1", "function": {"name": "read_file", "arguments": '{"path": "NOTES.md"}'}},
                {
                    "id": "2",
                    "function": {"name": "delete_path", "arguments": '{"path": "old.log"}'},
                },
            ]
        )
    finally:
        server.stop()
    assert out[0]["content"] == "hi\n"
    assert refused(out[1]["content"])
    assert (tmp_path / "old.log").exists()
    assert {s["function"]["name"] for s in module.SCHEMAS} == {"read_file", "delete_path"}
