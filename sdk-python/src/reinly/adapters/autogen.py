"""AutoGen adapter (17.3). Needs ``pip install "reinly[autogen]"`` (AutoGen 0.4+ ``autogen-core``).

    from reinly import Reinly, actions
    from reinly.adapters.autogen import govern_tool

    reinly = Reinly.from_env(framework="autogen")
    safe_shell = govern_tool(reinly, run_shell, lambda command: actions.terminal(shell=command))
    agent = AssistantAgent("ops", model_client=model_client, tools=[safe_shell])

* ``tool`` is an ``autogen_core.tools.BaseTool`` (e.g. ``FunctionTool``) or a plain function,
  sync or async, which is wrapped in a ``FunctionTool`` first, as ``AssistantAgent`` would.
* The governed tool keeps the name, description and argument schema.
* A rejection makes the call fail with a short message (AutoGen returns it to the model as a
  tool error, ``is_error=True``), so the agent can continue with something else.
* If Reinly can't decide, the tool does not run and the call fails with :data:`HALT_MESSAGE`
  ("stop now, do not try another way"). AutoGen can't be stopped from inside a tool: any
  exception that escapes its tool executor (even a ``BaseException``) leaves
  ``AssistantAgent`` waiting forever, so this adapter does *not* raise
  :class:`~reinly.adapters.base.GovernanceHalt`. To end a team when that happens, add
  :func:`halt_termination` to its termination condition; for a single agent, check
  :func:`was_halted` on the result. Every other governed call also fails closed while
  Reinly is down, so nothing runs ungoverned either way.
* The SDK's blocking calls run in a worker thread, so waiting for a human doesn't block the
  event loop.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from reinly.actions import Action
from reinly.adapters.base import HALT_ERRORS, AsyncGovernedTool, rejection_message
from reinly.client import Reinly
from reinly.config import Enforcement
from reinly.errors import ActionRejected

#: What the model sees when Reinly is unavailable; the marker lets code find it.
HALT_MARKER = "[reinly:halt]"
HALT_MESSAGE = (
    f"{HALT_MARKER} Reinly governance is unavailable, so this action was not run. "
    "Stop now: do not retry and do not try another way."
)


class ToolRefused(Exception):  # noqa: N818 - AutoGen shows the message to the model
    """Raised to AutoGen when governance refused the call; the message is for the model."""


class GovernanceUnavailableToolError(ToolRefused):
    """Raised to AutoGen when Reinly couldn't decide. ``error`` is the SDK error."""

    def __init__(self, error: Exception) -> None:
        super().__init__(HALT_MESSAGE)
        self.error = error


def was_halted(result: Any) -> bool:
    """True if any tool call in an AutoGen ``TaskResult`` (or message list) hit a Reinly outage."""
    messages = getattr(result, "messages", result) or []
    for message in messages:
        for item in getattr(message, "content", None) or []:
            if HALT_MARKER in str(getattr(item, "content", "")):
                return True
    return False


def halt_termination() -> Any:
    """An AutoGen termination condition that ends a team once Reinly was unavailable.

    Combine it with your own: ``termination = MaxMessageTermination(20) | halt_termination()``.
    """
    try:
        from autogen_agentchat.base import TerminatedException, TerminationCondition
        from autogen_agentchat.messages import StopMessage
    except ImportError as error:  # pragma: no cover - exercised without the extra
        raise ImportError("halt_termination needs autogen-agentchat") from error

    class ReinlyHaltTermination(TerminationCondition):  # type: ignore[misc]
        def __init__(self) -> None:
            self._terminated = False

        @property
        def terminated(self) -> bool:
            return self._terminated

        async def __call__(self, messages: Any) -> Any:
            if self._terminated:
                raise TerminatedException("Termination condition has already been reached")
            if was_halted(messages):
                self._terminated = True
                return StopMessage(
                    content="Stopped: Reinly governance was unavailable.", source="Reinly"
                )
            return None

        async def reset(self) -> None:
            self._terminated = False

    return ReinlyHaltTermination()


def _require_autogen() -> Any:
    try:
        import autogen_core.tools as tools
    except ImportError as error:  # pragma: no cover - exercised without the extra
        raise ImportError(
            'the AutoGen adapter needs autogen-core: pip install "reinly[autogen]"'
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
    """Wrap an AutoGen tool or a plain function. ``build`` receives the arguments as keywords."""
    tools = _require_autogen()
    if not isinstance(tool, tools.BaseTool):
        tool = tools.FunctionTool(tool, description=(tool.__doc__ or tool.__name__).strip())
    original = tool

    class ReinlyGovernedTool(tools.BaseTool):  # type: ignore[misc, name-defined]
        def __init__(self) -> None:
            super().__init__(
                args_type=original.args_type(),
                return_type=original.return_type(),
                name=original.name,
                description=original.description,
                strict=bool(getattr(original, "_strict", False)),
            )

        async def run(self, args: Any, cancellation_token: Any) -> Any:
            arguments = args.model_dump()

            async def run_original(**kwargs: Any) -> Any:
                return await original.run_json(kwargs, cancellation_token)

            governed = AsyncGovernedTool(
                client, original.name, run_original, build, mode=mode, timeout=timeout
            )
            try:
                return await governed(**arguments)
            except ActionRejected as error:
                raise ToolRefused(rejection_message(error)) from error
            except HALT_ERRORS as error:
                raise GovernanceUnavailableToolError(error) from error

    return ReinlyGovernedTool()


class AutoGenAdapter:
    """:class:`~reinly.adapters.base.ToolAdapter` for AutoGen."""

    framework = "autogen"

    def __init__(self, client: Reinly) -> None:
        self.client = client

    def wrap(
        self, tool: Any, build: Callable[..., Action], *, mode: Enforcement | None = None
    ) -> Any:
        return govern_tool(self.client, tool, build, mode=mode)
