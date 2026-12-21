"""Adapter interface, LangChain adapter and the conformance suite (12.2.1, 12.2.2, 12.2.4)."""

from __future__ import annotations

import sys
import types
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from reinly import ActionRejected, Reinly
from reinly.actions import Action
from reinly.adapters import GovernedTool, rejection_message
from reinly.adapters.conformance import check_adapter
from reinly.errors import ActionBlocked, KillSwitchActive


def test_plain_adapter_conforms() -> None:
    def wrap(
        client: Reinly, tool: Callable[..., Any], build: Callable[..., Action], mode: str
    ) -> Any:
        return GovernedTool(client, "shell", tool, build, mode=mode)  # type: ignore[arg-type]

    def invoke(wrapped: Any, arguments: dict[str, Any]) -> tuple[str, Any]:
        try:
            return "ok", wrapped(**arguments)
        except ActionRejected as error:
            return "refused", rejection_message(error)

    check_adapter(wrap, invoke)


def test_rejection_messages_are_short_and_say_not_to_retry() -> None:
    blocked = ActionBlocked(
        "x",
        code="POLICY_DENIED",
        payload={"decision": {"matched_rules": [{"rule_id": "deny-prod-db-writes"}]}},
    )
    assert rejection_message(blocked) == (
        "Blocked by governance policy 'deny-prod-db-writes' (POLICY_DENIED). "
        "Do not retry this action."
    )
    assert "stopped" in rejection_message(KillSwitchActive("x"))


# ------------------------------------------------------------------ LangChain (stubbed)


class ToolException(Exception):
    pass


class StructuredTool:
    """The parts of langchain_core.tools.StructuredTool the adapter uses."""

    def __init__(
        self,
        func: Callable[..., Any],
        name: str,
        description: str,
        args_schema: Any,
        handle_tool_error: bool,
    ) -> None:
        self.func, self.name, self.description = func, name, description
        self.args_schema, self.handle_tool_error = args_schema, handle_tool_error

    @classmethod
    def from_function(cls, **kwargs: Any) -> StructuredTool:
        return cls(**kwargs)

    def invoke(self, arguments: dict[str, Any]) -> Any:
        try:
            return self.func(**arguments)
        except ToolException as error:
            if self.handle_tool_error:
                return f"TOOL_ERROR: {error}"
            raise


@pytest.fixture
def fake_langchain() -> Iterator[None]:
    core = types.ModuleType("langchain_core")
    tools = types.ModuleType("langchain_core.tools")
    callbacks = types.ModuleType("langchain_core.callbacks")
    tools.StructuredTool = StructuredTool  # type: ignore[attr-defined]
    tools.ToolException = ToolException  # type: ignore[attr-defined]
    callbacks.BaseCallbackHandler = object  # type: ignore[attr-defined]
    saved = {
        k: sys.modules.get(k)
        for k in ("langchain_core", "langchain_core.tools", "langchain_core.callbacks")
    }
    sys.modules.update(
        {
            "langchain_core": core,
            "langchain_core.tools": tools,
            "langchain_core.callbacks": callbacks,
        }
    )
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value


def test_langchain_adapter_conforms(fake_langchain: None) -> None:
    from reinly.adapters.langchain import LangChainAdapter

    class OriginalTool:
        def __init__(self, func: Callable[..., Any]) -> None:
            self.func = func
            self.name = "shell"
            self.description = "Run a shell command"
            self.args_schema = {"command": str}

        def invoke(self, arguments: dict[str, Any]) -> Any:
            return self.func(**arguments)

    def wrap(
        client: Reinly, tool: Callable[..., Any], build: Callable[..., Action], mode: str
    ) -> Any:
        wrapped = LangChainAdapter(client).wrap(OriginalTool(tool), build, mode=mode)  # type: ignore[arg-type]
        assert (wrapped.name, wrapped.description) == ("shell", "Run a shell command")
        assert wrapped.args_schema == {"command": str}
        return wrapped

    def invoke(wrapped: Any, arguments: dict[str, Any]) -> tuple[str, Any]:
        result = wrapped.invoke(arguments)
        if isinstance(result, str) and result.startswith("TOOL_ERROR: "):
            return "refused", result.removeprefix("TOOL_ERROR: ")
        return "ok", result

    check_adapter(wrap, invoke)


def test_usage_callback_records_tokens(fake_langchain: None) -> None:
    from reinly.adapters.langchain import UsageCallback
    from reinly.testing import MockReinlyServer

    with MockReinlyServer() as server:
        client = Reinly(server.url, server.api_key, environment="test")
        handler = UsageCallback(client)
        response = types.SimpleNamespace(
            llm_output={
                "token_usage": {"prompt_tokens": 12, "completion_tokens": 3},
                "model_name": "m",
            }
        )
        handler.on_llm_end(response)
        assert len(client.usage) == 1
        assert client.usage.flush() == 1
        assert server.usage[0]["input_tokens"] == 12


def test_usage_callback_reads_chat_message_usage_and_guesses_the_provider(
    fake_langchain: None,
) -> None:
    from reinly.adapters.langchain import UsageCallback, extract_usage, guess_provider
    from reinly.testing import MockReinlyServer

    def chat(model: str, inp: int, out: int) -> Any:
        message = types.SimpleNamespace(
            usage_metadata={"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out},
            response_metadata={"model_name": model},
        )
        return types.SimpleNamespace(message=message)

    response = types.SimpleNamespace(
        generations=[[chat("claude-haiku-4-5-20251001", 120, 30)], [chat("gpt-5.4", 7, 1)]],
        llm_output={"token_usage": {"prompt_tokens": 999, "completion_tokens": 999}},
    )
    assert extract_usage(response) == [
        ("anthropic", "claude-haiku-4-5-20251001", 120, 30),
        ("openai", "gpt-5.4", 7, 1),
    ]  # per-message usage wins over llm_output: nothing counted twice
    assert guess_provider("my-local-model") == "unknown"

    with MockReinlyServer() as server:
        client = Reinly(server.url, server.api_key, environment="test")
        UsageCallback(client, provider="azure").on_llm_end(response)
        assert client.usage.flush() == 2
        assert {r["provider"] for r in server.usage} == {"azure"}


def test_usage_callback_ignores_responses_without_usage(fake_langchain: None) -> None:
    from reinly.adapters.langchain import extract_usage

    assert extract_usage(types.SimpleNamespace(generations=[], llm_output=None)) == []
    assert extract_usage(object()) == []
