"""The standard adapter interface (12.2.1).

An adapter wraps a framework's tool so that every call goes through Reinly first. All
adapters share :class:`GovernedTool` for the governance part and differ only in how they
plug into the framework and how they report a rejection back to it:

* **Rejected** (``ActionRejected``): the tool did not run. The model gets a short message
  it can read, saying not to retry (``rejection_message``). How that message is delivered
  is framework specific (LangChain: ``ToolException``).
* **Reinly unavailable** (``GovernanceUnavailable`` and other infrastructure errors): the
  tool did not run, and the error is **re-raised** so the agent stops. It is never turned
  into "tool failed, try something else", which would invite a workaround
  (11-errors-and-exceptions.md §4).

Some frameworks (CrewAI, AutoGen, the OpenAI Agents SDK, Anthropic's tool runner) catch every
``Exception`` a tool raises and hand it to the model as a tool error, so a re-raised
``GovernanceUnavailable`` would be turned into "try something else". Their adapters raise
:class:`GovernanceHalt` instead: a ``BaseException`` those ``except Exception`` blocks don't
catch, so the run stops. ``halt.error`` is the original SDK error.

An adapter must pass :mod:`reinly.adapters.conformance`.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from reinly.actions import Action
from reinly.client import Reinly
from reinly.config import Enforcement
from reinly.errors import (
    ActionRejected,
    AgentSuspended,
    ApprovalRejected,
    ApprovalTimeout,
    AuthenticationError,
    ConfigurationError,
    GovernanceUnavailable,
    InvalidAction,
    KillSwitchActive,
    RateLimited,
)
from reinly.models import ActionStatus

#: SDK errors that mean "governance can't answer": the tool must not run and the agent must
#: stop. (``ExecutionError`` is different: the gateway ran the action and it failed, which is
#: an ordinary tool failure the model may see.)
HALT_ERRORS: tuple[type[Exception], ...] = (
    GovernanceUnavailable,
    AuthenticationError,
    ConfigurationError,
    RateLimited,
    InvalidAction,
)


class GovernanceHalt(BaseException):
    """Stops an agent run when Reinly can't decide (see the module docstring).

    Deliberately a ``BaseException``: frameworks that catch ``Exception`` around tools would
    otherwise feed the error to the model, which may then look for another way to do the
    same thing. Catch it at the top of your program if you want to log and exit cleanly.
    """

    def __init__(self, error: Exception) -> None:
        super().__init__(f"Reinly governance unavailable, stopping the agent: {error}")
        self.error = error


def rejection_message(error: ActionRejected) -> str:
    """What the model is told when governance said no. Short, factual, no retry."""
    if isinstance(error, KillSwitchActive):
        return "All agents have been stopped by an administrator. Stop working and do not retry."
    if isinstance(error, AgentSuspended):
        return "This agent has been suspended by an administrator. Stop and do not retry."
    if isinstance(error, ApprovalRejected):
        reason = error.approver_reason
        return (
            "A human reviewer rejected this action"
            + (f": {reason}" if reason else "")
            + (". Do not retry it.")
        )
    if isinstance(error, ApprovalTimeout):
        return "No human approved this action in time. Do not retry it without being asked."
    decision = error.payload.get("decision") if isinstance(error.payload, dict) else None
    rules = (decision or {}).get("matched_rules") if isinstance(decision, dict) else None
    rule = rules[0].get("rule_id") if rules and isinstance(rules[0], dict) else None
    where = f" policy '{rule}'" if rule else ""
    return f"Blocked by governance{where} ({error.code or 'denied'}). Do not retry this action."


class ToolAdapter(Protocol):
    """What every framework adapter provides."""

    framework: str

    def wrap(
        self, tool: Any, build: Callable[..., Action], *, mode: Enforcement | None = None
    ) -> Any:
        """Return a framework-native tool that runs ``tool`` only when Reinly allows it."""
        ...


@dataclass
class GovernedTool:
    """Framework-independent governed callable: ``GovernedTool(...)(**arguments)``.

    ``run`` is the tool's own implementation (used in advisory mode). ``build`` turns the
    call's arguments into the :class:`Action` they stand for.
    """

    client: Reinly
    name: str
    run: Callable[..., Any]
    build: Callable[..., Action]
    mode: Enforcement | None = None
    timeout: float | None = None

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        mode = self.mode or self.client.config.enforcement
        action = self.build(*args, **kwargs).with_context(tool_name=self.name)
        if mode == "gateway":
            status = self.client.run(action, timeout=self.timeout)
            return gateway_output(status)
        with self.client.section(action, timeout=self.timeout) as section:
            result = self.run(*args, **kwargs)
            section.summary = f"{self.name} completed"
            return result


def gateway_output(status: ActionStatus) -> Any:
    """What a tool returns after the gateway ran it: the most useful part of the result."""
    result = status.result or {}
    for key in ("stdout", "content", "rows", "response_body"):
        if result.get(key) not in (None, ""):
            return result[key]
    return result or status.status


@dataclass(frozen=True)
class Outcome:
    """What a governed call came to: ``ok`` with the value, or refused with a message."""

    ok: bool
    value: Any


def decide(call: Callable[[], Any]) -> Outcome:
    """Run a governed call; refusals become an :class:`Outcome`, outages a halt."""
    try:
        return Outcome(True, call())
    except ActionRejected as error:
        return Outcome(False, rejection_message(error))
    except HALT_ERRORS as error:
        raise GovernanceHalt(error) from error


async def adecide(call: Callable[[], Awaitable[Any]]) -> Outcome:
    """Async :func:`decide`."""
    try:
        return Outcome(True, await call())
    except ActionRejected as error:
        return Outcome(False, rejection_message(error))
    except HALT_ERRORS as error:
        raise GovernanceHalt(error) from error


@dataclass
class AsyncGovernedTool:
    """:class:`GovernedTool` for async frameworks.

    ``run`` may be sync or async. The SDK's blocking calls (propose, wait for approval,
    report) run in a worker thread so the event loop keeps going while a human decides.
    """

    client: Reinly
    name: str
    run: Callable[..., Any]
    build: Callable[..., Action]
    mode: Enforcement | None = None
    timeout: float | None = None

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        mode = self.mode or self.client.config.enforcement
        action = self.build(*args, **kwargs).with_context(tool_name=self.name)
        if mode == "gateway":
            status = await asyncio.to_thread(self.client.run, action, timeout=self.timeout)
            return gateway_output(status)
        manager = self.client.section(action, timeout=self.timeout)
        section = await asyncio.to_thread(manager.__enter__)
        try:
            result = self.run(*args, **kwargs)
            if inspect.isawaitable(result):
                result = await result
        except BaseException as error:
            await asyncio.to_thread(manager.__exit__, type(error), error, error.__traceback__)
            raise
        section.summary = f"{self.name} completed"
        await asyncio.to_thread(manager.__exit__, None, None, None)
        return result
