"""LangChain adapter (12.2.2). Needs ``pip install "reinly[langchain]"``.

    from reinly import Reinly, actions
    from reinly.adapters.langchain import govern_tool, UsageCallback

    reinly = Reinly.from_env(framework="langchain")
    safe_shell = govern_tool(reinly, shell_tool,
                             lambda command: actions.terminal(shell=command), mode="gateway")
    agent = create_agent(model, tools=[safe_shell], callbacks=[UsageCallback(reinly)])

* The governed tool keeps the original name, description and argument schema, so the
  model sees the same tool.
* A rejection becomes a ``ToolException`` with a short message for the model
  (``handle_tool_error`` is on), so the agent can continue with something else.
* If Reinly is unavailable the error is re-raised and the run stops: no silent fallback.
* ``UsageCallback`` records LLM token usage into the SDK's offline buffer (``/v1/usage``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from reinly.actions import Action
from reinly.adapters.base import GovernedTool, rejection_message
from reinly.client import Reinly
from reinly.config import Enforcement
from reinly.errors import ActionRejected


def _require_langchain() -> Any:
    try:
        import langchain_core.tools as tools
    except ImportError as error:  # pragma: no cover - exercised without the extra
        raise ImportError(
            'the LangChain adapter needs langchain-core: pip install "reinly[langchain]"'
        ) from error
    return tools


def govern_tool(
    client: Reinly,
    tool: Any,
    build: Callable[..., Action],
    *,
    mode: Enforcement | None = None,
    timeout: float | None = None,
) -> Any:
    """Wrap a LangChain tool (anything with ``name``, ``description`` and ``invoke``)."""
    tools = _require_langchain()
    name = str(tool.name)

    def run_original(**kwargs: Any) -> Any:
        return tool.invoke(kwargs)

    governed = GovernedTool(client, name, run_original, build, mode=mode, timeout=timeout)

    def call(**kwargs: Any) -> Any:
        try:
            return governed(**kwargs)
        except ActionRejected as error:
            raise tools.ToolException(rejection_message(error)) from error

    return tools.StructuredTool.from_function(
        func=call,
        name=name,
        description=str(getattr(tool, "description", "") or name),
        args_schema=getattr(tool, "args_schema", None),
        handle_tool_error=True,
    )


class LangChainAdapter:
    """:class:`~reinly.adapters.base.ToolAdapter` for LangChain."""

    framework = "langchain"

    def __init__(self, client: Reinly) -> None:
        self.client = client

    def wrap(
        self, tool: Any, build: Callable[..., Action], *, mode: Enforcement | None = None
    ) -> Any:
        return govern_tool(self.client, tool, build, mode=mode)


MODEL_PROVIDERS = (
    ("gpt-", "openai"), ("o1", "openai"), ("o3", "openai"), ("o4", "openai"),
    ("claude-", "anthropic"), ("gemini-", "google"), ("mistral", "mistral"),
    ("mixtral", "mistral"), ("command", "cohere"), ("llama", "meta"),
)  # fmt: skip


def guess_provider(model: str) -> str:
    """Provider from a model name, for callbacks that don't say (``unknown`` if unsure)."""
    name = model.lower()
    for prefix, provider in MODEL_PROVIDERS:
        if name.startswith(prefix):
            return provider
    return "unknown"


def extract_usage(response: Any, **kwargs: Any) -> list[tuple[str, str, int, int]]:
    """(provider, model, input, output) per LLM result, from either place LangChain puts it.

    Chat models put ``usage_metadata`` (``input_tokens``/``output_tokens``) and
    ``response_metadata`` (``model_name`` or ``model``) on each generation's message. Older
    LLM classes put ``token_usage`` (``prompt_tokens``/``completion_tokens``) and
    ``model_name`` in ``llm_output``. Per-message usage wins, so nothing is counted twice.
    """
    found: list[tuple[str, str, int, int]] = []
    for batch in getattr(response, "generations", None) or []:
        for generation in batch or []:
            message = getattr(generation, "message", None)
            usage = getattr(message, "usage_metadata", None) or {}
            meta = getattr(message, "response_metadata", None) or {}
            inp, out = int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
            if inp or out:
                model = str(meta.get("model_name") or meta.get("model") or "unknown")
                provider = str(meta.get("model_provider") or kwargs.get("provider") or "")
                found.append((provider or guess_provider(model), model, inp, out))
    if found:
        return found
    output = getattr(response, "llm_output", None) or {}
    usage = output.get("token_usage") or output.get("usage") or {}
    model = str(output.get("model_name") or output.get("model") or "unknown")
    provider = str(output.get("provider") or kwargs.get("provider") or "") or guess_provider(model)
    prompt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    completion = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    return [(provider, model, prompt, completion)] if prompt or completion else []


def UsageCallback(client: Reinly, *, provider: str | None = None) -> Any:  # noqa: N802
    """A LangChain callback handler that records token usage (offline buffered, 15.11).

    ``provider`` overrides the provider for every record (useful for proxies and self-hosted
    models whose names don't say who serves them).
    """
    try:
        from langchain_core.callbacks import BaseCallbackHandler
    except ImportError as error:  # pragma: no cover
        raise ImportError('pip install "reinly[langchain]"') from error

    class _Usage(BaseCallbackHandler):  # type: ignore[misc]
        def on_llm_end(self, response: Any, **kwargs: Any) -> None:
            for found_provider, model, inp, out in extract_usage(response, **kwargs):
                client.usage.record(provider or found_provider, model, inp, out)

    return _Usage()
