"""CrewAI adapter (17.1). Needs ``pip install "reinly[crewai]"`` (CrewAI 1.x).

    from reinly import Reinly, actions
    from reinly.adapters.crewai import govern_tool

    reinly = Reinly.from_env(framework="crewai")
    safe_shell = govern_tool(reinly, shell_tool, lambda command: actions.terminal(shell=command))
    agent = Agent(role="...", goal="...", backstory="...", tools=[safe_shell])

* The governed tool keeps the original name, description and argument schema.
* A rejection is returned to the agent as the tool's output: a short message saying not to
  retry. CrewAI shows tool output to the model, so the agent can carry on with something else.
* If Reinly can't decide, :class:`~reinly.adapters.base.GovernanceHalt` is raised. CrewAI
  catches ``Exception`` around tools (and retries, then "moves on"); a halt is a
  ``BaseException``, so it ends ``crew.kickoff()`` instead.
* CrewAI's tool-result cache is off for governed tools: every call is a decision, and the
  audit trail matches what the agent tried to do.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from reinly.actions import Action
from reinly.adapters.base import GovernedTool, decide
from reinly.client import Reinly
from reinly.config import Enforcement


def _require_crewai() -> Any:
    try:
        from crewai.tools import BaseTool
    except ImportError as error:  # pragma: no cover - exercised without the extra
        raise ImportError(
            'the CrewAI adapter needs crewai: pip install "reinly[crewai]"'
        ) from error
    return BaseTool


def _plain_description(tool: Any) -> str:
    """The tool's own description. Some CrewAI 1.x releases rewrite ``description`` to
    "Tool Name: ... Tool Arguments: ... Tool Description: <text>"; copying that into the
    governed tool would make CrewAI wrap it a second time."""
    text = str(getattr(tool, "description", "") or getattr(tool, "name", ""))
    marker = "Tool Description: "
    if text.startswith("Tool Name: ") and marker in text:
        return text.split(marker, 1)[1]
    return text


def _never_cache(_arguments: Any = None, _result: Any = None) -> bool:
    return False


def govern_tool(
    client: Reinly,
    tool: Any,
    build: Callable[..., Action],
    *,
    mode: Enforcement | None = None,
    timeout: float | None = None,
) -> Any:
    """Wrap a CrewAI tool (a ``BaseTool`` instance, including ``@tool`` functions).

    ``build`` receives the tool's arguments as keywords and returns the :class:`Action`.
    """
    base_tool = _require_crewai()
    name = str(tool.name)

    def run_original(**kwargs: Any) -> Any:
        return tool.run(**kwargs)

    governed = GovernedTool(client, name, run_original, build, mode=mode, timeout=timeout)

    class ReinlyGovernedTool(base_tool):  # type: ignore[misc, valid-type]
        def _run(self, *args: Any, **kwargs: Any) -> Any:
            return decide(lambda: governed(*args, **kwargs)).value

    governed_tool = ReinlyGovernedTool(
        name=name,
        description=_plain_description(tool),
        args_schema=tool.args_schema,
        cache_function=_never_cache,
        result_as_answer=bool(getattr(tool, "result_as_answer", False)),
    )
    return governed_tool


class CrewAIAdapter:
    """:class:`~reinly.adapters.base.ToolAdapter` for CrewAI."""

    framework = "crewai"

    def __init__(self, client: Reinly) -> None:
        self.client = client

    def wrap(
        self, tool: Any, build: Callable[..., Action], *, mode: Enforcement | None = None
    ) -> Any:
        return govern_tool(self.client, tool, build, mode=mode)
