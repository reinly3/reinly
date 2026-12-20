"""The synchronous client (12.1.2-12.1.7, 12.1.10).

    from reinly import Reinly, actions

    reinly = Reinly.from_env()                       # REINLY_BASE_URL, REINLY_API_KEY
    status = reinly.run(actions.terminal(["pytest", "-q"]))   # gateway mode: Reinly runs it
    print(status.result)

The main calls:

* :meth:`Reinly.propose` - send an action, get its :class:`ActionStatus` (no exceptions for
  governance outcomes).
* :meth:`Reinly.authorize` - propose and wait until it is authorised; raises an
  :class:`~reinly.errors.ActionRejected` subclass if not. In advisory mode the agent then
  runs the action itself and reports the result.
* :meth:`Reinly.run` - authorize and, in gateway mode, execute through the gateway; raises
  :class:`~reinly.errors.ExecutionError` if the execution failed.
* :meth:`Reinly.governed` / :meth:`Reinly.section` - decorator and context manager.

Anything that goes wrong (network, timeouts, server errors, unknown answers) raises; the
governed code is never run unless Reinly authorised it (fail closed).
"""

from __future__ import annotations

import contextlib
import functools
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, ParamSpec, TypeVar

from reinly._version import __version__
from reinly.actions import Action
from reinly.buffer import UsageBuffer
from reinly.config import Enforcement, ReinlyConfig
from reinly.errors import (
    AgentSuspended,
    ApprovalTimeout,
    ExecutionError,
    ExecutionFailed,
    ExecutionTimeout,
    GovernanceUnavailable,
    KillSwitchActive,
    from_status,
)
from reinly.models import ActionStatus
from reinly.transport import Transport

P = ParamSpec("P")
R = TypeVar("R")
MAX_WAIT_SECONDS = 30
ResultStatus = Literal["succeeded", "failed", "timeout", "cancelled"]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def raise_for_outcome(status: ActionStatus) -> ActionStatus:
    """Return the status if the action is authorised or done; raise otherwise."""
    if status.status in ("approved", "succeeded"):
        return status
    if status.status == "executing":
        return status
    if status.status == "failed":
        error = from_status(status.raw)
        if isinstance(error, ExecutionError):
            raise error
        raise ExecutionFailed(
            error.message, code=status.reason_code, action_id=status.action_id, payload=status.raw
        )
    if status.status in ("blocked", "rejected", "cancelled"):
        raise from_status(status.raw)
    if status.status == "pending_approval":
        raise ApprovalTimeout(
            "still waiting for approval when the local wait ended",
            code="APPROVAL_WAIT_TIMEOUT",
            action_id=status.action_id,
            payload=status.raw,
        )
    raise GovernanceUnavailable(
        f"unexpected action status {status.status!r}; the governed call was not made",
        action_id=status.action_id,
        payload=status.raw,
    )


@dataclass
class Section:
    """Handle given by :meth:`Reinly.section`. Set ``summary`` / ``rows_affected`` etc."""

    status: ActionStatus
    started_at: str = field(default_factory=_now)
    summary: str | None = None
    exit_code: int | None = None
    http_status: int | None = None
    rows_affected: int | None = None

    @property
    def action_id(self) -> str:
        return self.status.action_id


class Reinly:
    """Synchronous Reinly client. Thread safe; reuse one per agent process."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        config: ReinlyConfig | None = None,
        **options: Any,
    ) -> None:
        if config is None:
            config = ReinlyConfig.from_env(base_url=base_url, api_key=api_key, **options)
        elif options or base_url or api_key:
            overrides = dict(
                options, **{k: v for k, v in (("base_url", base_url), ("api_key", api_key)) if v}
            )
            config = config.with_options(**overrides)
        self.config = config
        self.transport = Transport(config)
        self.usage = UsageBuffer(self.transport)
        self._stopped: str | None = None  # set by the kill-switch watcher
        self._watcher: threading.Thread | None = None
        self._watch_stop = threading.Event()

    @classmethod
    def from_env(cls, **options: Any) -> Reinly:
        return cls(config=ReinlyConfig.from_env(**options))

    # ================================================================ low level

    def propose(
        self,
        action: Action,
        *,
        enforcement: Enforcement | None = None,
        wait_seconds: int = MAX_WAIT_SECONDS,
        auto_execute_on_approval: bool = False,
        idempotency_key: str | None = None,
    ) -> ActionStatus:
        """Send an action. Returns its status; governance outcomes are not exceptions here."""
        self._check_local_stop()
        action = action.with_context(
            sdk_version=f"reinly-python/{__version__}",
            framework=action.context.get("framework") or self.config.framework,
            framework_version=action.context.get("framework_version")
            or self.config.framework_version,
        )
        body = {
            "action": action.to_dict(),
            "enforcement": enforcement or self.config.enforcement,
            "wait_seconds": max(0, min(MAX_WAIT_SECONDS, wait_seconds)),
            "auto_execute_on_approval": auto_execute_on_approval,
            # Always sent, so a retried proposal is the same proposal (no duplicates).
            "idempotency_key": idempotency_key or uuid.uuid4().hex,
        }
        response = self.transport.request(
            "POST", "/v1/actions", json_body=body, idempotent=True, extra_timeout=wait_seconds
        )
        return self._status(response.body)

    def get(self, action_id: str, *, wait_seconds: int = 0) -> ActionStatus:
        seconds = max(0, min(MAX_WAIT_SECONDS, wait_seconds))
        response = self.transport.request(
            "GET",
            f"/v1/actions/{action_id}",
            params={"wait_seconds": seconds},
            extra_timeout=seconds,
        )
        return self._status(response.body)

    def wait(
        self,
        action: ActionStatus | str,
        *,
        timeout: float | None = None,
        on_update: Callable[[ActionStatus], None] | None = None,
    ) -> ActionStatus:
        """Long-poll until the action is authorised or finished (12.1.7, blocking mode)."""
        status = action if isinstance(action, ActionStatus) else self.get(action)
        deadline = time.monotonic() + (
            timeout if timeout is not None else self.config.approval_timeout_s
        )
        while status.is_waiting:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            status = self.get(
                status.action_id, wait_seconds=int(min(MAX_WAIT_SECONDS, max(1, remaining)))
            )
            if on_update is not None:
                on_update(status)
        return status

    def wait_in_background(
        self,
        action: ActionStatus | str,
        on_decision: Callable[[ActionStatus | None, BaseException | None], None],
        *,
        timeout: float | None = None,
    ) -> threading.Thread:
        """Callback mode (12.1.7): wait in a daemon thread, then call ``on_decision``.

        ``on_decision(status, None)`` when authorised or done; ``(None, error)`` with the
        exception that :meth:`authorize` would have raised.
        """

        def run() -> None:
            try:
                status = raise_for_outcome(self.wait(action, timeout=timeout))
            except BaseException as error:
                on_decision(None, error)
            else:
                on_decision(status, None)

        thread = threading.Thread(target=run, name="reinly-approval-wait", daemon=True)
        thread.start()
        return thread

    def execute(self, action_id: str) -> ActionStatus:
        response = self.transport.request(
            "POST",
            f"/v1/actions/{action_id}/execute",
            json_body={"wait_seconds": MAX_WAIT_SECONDS},
            idempotent=True,
            extra_timeout=MAX_WAIT_SECONDS,
        )
        return self._status(response.body)

    def cancel(self, action_id: str) -> ActionStatus:
        response = self.transport.request(
            "POST", f"/v1/actions/{action_id}/cancel", idempotent=True
        )
        return self._status(response.body)

    def report(
        self,
        action_id: str,
        status: ResultStatus,
        *,
        started_at: str,
        finished_at: str | None = None,
        summary: str | None = None,
        error_message: str | None = None,
        exit_code: int | None = None,
        http_status: int | None = None,
        rows_affected: int | None = None,
    ) -> ActionStatus:
        """Advisory mode: tell Reinly how the action the agent ran went."""
        body: dict[str, Any] = {
            "status": status,
            "started_at": started_at,
            "finished_at": finished_at or _now(),
        }
        for key, value in (
            ("summary", summary),
            ("error_message", error_message),
            ("exit_code", exit_code),
            ("http_status", http_status),
            ("rows_affected", rows_affected),
        ):
            if value is not None:
                body[key] = value[:4000] if isinstance(value, str) else value
        response = self.transport.request(
            "POST", f"/v1/actions/{action_id}/result", json_body=body, idempotent=False
        )
        return self._status(response.body)

    def me(self) -> dict[str, Any]:
        """This agent's identity, status and the global kill switch (polling fallback)."""
        response = self.transport.request("GET", "/v1/agents/me")
        body = response.body if isinstance(response.body, dict) else {}
        return dict(body)

    # ================================================================ high level

    def authorize(
        self,
        action: Action,
        *,
        enforcement: Enforcement | None = None,
        timeout: float | None = None,
        auto_execute_on_approval: bool = False,
        on_update: Callable[[ActionStatus], None] | None = None,
    ) -> ActionStatus:
        """Propose and wait. Returns an authorised (or, with the gateway, finished) status."""
        status = self.propose(
            action, enforcement=enforcement, auto_execute_on_approval=auto_execute_on_approval
        )
        if on_update is not None:
            on_update(status)
        return raise_for_outcome(self.wait(status, timeout=timeout, on_update=on_update))

    def run(
        self,
        action: Action,
        *,
        timeout: float | None = None,
        on_update: Callable[[ActionStatus], None] | None = None,
    ) -> ActionStatus:
        """Gateway mode end to end: authorise, execute, return the finished status."""
        status = self.authorize(action, enforcement="gateway", timeout=timeout, on_update=on_update)
        if status.status == "approved":
            status = self.execute(status.action_id)
        if status.status == "executing":
            status = self.wait(status, timeout=timeout, on_update=on_update)
            if status.status == "executing":
                raise ExecutionTimeout(
                    "still executing when the local wait ended",
                    action_id=status.action_id,
                    payload=status.raw,
                )
        return raise_for_outcome(status)

    def governed(
        self,
        build: Callable[..., Action],
        *,
        mode: Enforcement | None = None,
        timeout: float | None = None,
    ) -> Callable[[Callable[P, R]], Callable[P, R | ActionStatus]]:
        """Decorator (12.1.5): govern every call of a function or tool.

        ``build`` receives the call's arguments and returns the :class:`Action` it stands for.

        * ``mode="advisory"``: the call is authorised first; the function runs only if it is,
          and its outcome is reported. Returns what the function returns.
        * ``mode="gateway"`` (the default when the client is in gateway mode): the function
          body is **not** run; Reinly's gateway executes the action. Returns the finished
          :class:`ActionStatus`.

        Rejections raise :class:`~reinly.errors.ActionRejected`; outages raise
        :class:`~reinly.errors.GovernanceUnavailable`. Either way the function is not run.
        """
        chosen = mode or self.config.enforcement

        def decorate(func: Callable[P, R]) -> Callable[P, R | ActionStatus]:
            @functools.wraps(func)
            def wrapper(*args: P.args, **kwargs: P.kwargs) -> R | ActionStatus:
                action = build(*args, **kwargs).with_context(tool_name=func.__qualname__)
                if chosen == "gateway":
                    return self.run(action, timeout=timeout)
                with self.section(action, timeout=timeout) as section:
                    result = func(*args, **kwargs)
                    section.summary = section.summary or f"{func.__qualname__} returned"
                    return result

            wrapper.__reinly_governed__ = True  # type: ignore[attr-defined]
            return wrapper

        return decorate

    @contextmanager
    def section(self, action: Action, *, timeout: float | None = None) -> Iterator[Section]:
        """Context manager (12.1.6): authorise on entry, report the outcome on exit (advisory)."""
        status = self.authorize(action, enforcement="advisory", timeout=timeout)
        section = Section(status)
        try:
            yield section
        except BaseException as error:
            self._report_quietly(
                section, "failed", error_message=f"{type(error).__name__}: {error}"
            )
            raise
        self._report_quietly(section, "succeeded")

    def _report_quietly(self, section: Section, status: ResultStatus, **extra: Any) -> None:
        with contextlib.suppress(GovernanceUnavailable):  # work done; the server reaps later
            self.report(
                section.action_id,
                status,
                started_at=section.started_at,
                summary=section.summary,
                exit_code=section.exit_code,
                http_status=section.http_status,
                rows_affected=section.rows_affected,
                **extra,
            )

    # ================================================================ kill switch (11.9)

    def watch_kill_switch(self, interval_s: float | None = None) -> None:
        """Poll ``/v1/agents/me`` in the background; once stopped, calls fail locally at once.

        The server enforces the kill switch on every request anyway; this only makes the
        agent notice sooner and stop *before* trying.
        """
        if self._watcher is not None:
            return
        every = interval_s or self.config.poll_interval_s

        def loop() -> None:
            while not self._watch_stop.wait(every):
                self.refresh_kill_switch()

        self._watcher = threading.Thread(target=loop, name="reinly-kill-switch", daemon=True)
        self._watcher.start()

    def refresh_kill_switch(self) -> str | None:
        try:
            me = self.me()
        except AgentSuspended as error:
            self._stopped = error.code or "AGENT_SUSPENDED"
        except Exception:
            return self._stopped
        else:
            if me.get("global_kill_switch_engaged"):
                self._stopped = "KILL_SWITCH_ACTIVE"
            elif me.get("status") not in (None, "active"):
                self._stopped = "AGENT_SUSPENDED"
            else:
                self._stopped = None
        return self._stopped

    def _check_local_stop(self) -> None:
        if self._stopped == "KILL_SWITCH_ACTIVE":
            raise KillSwitchActive(
                "all agents are stopped (global kill switch)", code="KILL_SWITCH_ACTIVE"
            )
        if self._stopped:
            raise AgentSuspended("this agent is suspended", code=self._stopped)

    # ================================================================ misc

    def _status(self, body: Any) -> ActionStatus:
        if not isinstance(body, dict) or "action_id" not in body or "status" not in body:
            raise GovernanceUnavailable("unexpected response from Reinly; the call was not made")
        return ActionStatus.parse(body)

    def close(self) -> None:
        self._watch_stop.set()
        self.usage.flush(raise_errors=False)

    def __enter__(self) -> Reinly:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def register_agent(
    base_url: str,
    admin_token: str,
    name: str,
    *,
    roles: list[str] | None = None,
    enforcement_mode: Enforcement = "gateway",
    description: str | None = None,
    parent_id: str | None = None,
    timeout: float = 10.0,
) -> tuple[dict[str, Any], str]:
    """Register an agent with an **admin** token (12.1.3). Returns (agent, its API key).

    The API key is shown once: store it in your secret manager, then give it to the agent
    (``REINLY_API_KEY``). Agents can't register themselves.
    """
    import json
    import urllib.error
    import urllib.request

    body: dict[str, Any] = {"name": name, "enforcement_mode": enforcement_mode}
    body.update(
        {
            k: v
            for k, v in (("roles", roles), ("description", description), ("parent_id", parent_id))
            if v
        }
    )
    request = urllib.request.Request(  # noqa: S310 - caller-supplied API URL
        base_url.rstrip("/") + "/v1/agents",
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {admin_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as raw:  # noqa: S310
            created = json.loads(raw.read())
    except urllib.error.HTTPError as error:
        from reinly.errors import from_problem

        try:
            problem = json.loads(error.read())
        except ValueError:
            problem = {}
        raise from_problem(error.code, problem, None) from error
    except OSError as error:
        raise GovernanceUnavailable(
            f"Reinly could not be reached ({type(error).__name__})"
        ) from error
    return created["agent"], created["api_key"]["api_key"]


__all__ = ["Reinly", "Section", "raise_for_outcome", "register_agent"]
