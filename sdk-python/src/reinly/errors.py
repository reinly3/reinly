"""SDK exceptions (12.1.9; docs/architecture/11-errors-and-exceptions.md §4).

``ActionRejected`` and its subclasses mean *the governed call did not run because Reinly
said no*. Agent code can handle all of them with ``except ActionRejected``. Infrastructure
problems (``GovernanceUnavailable``) are separate: an agent must stop, not look for a
workaround.
"""

from __future__ import annotations

from typing import Any


class ReinlyError(Exception):
    """Base class for everything the SDK raises."""

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        action_id: str | None = None,
        request_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.action_id = action_id
        self.request_id = request_id
        self.payload = payload or {}

    def __str__(self) -> str:
        parts = [self.message]
        if self.code:
            parts.append(f"code={self.code}")
        if self.action_id:
            parts.append(f"action_id={self.action_id}")
        return " ".join(parts)


class ConfigurationError(ReinlyError):
    """Bad SDK configuration (missing URL or key, a dev-only option outside dev)."""


class AuthenticationError(ReinlyError):
    """The API key or token was refused (after one refresh attempt)."""


class GovernanceUnavailable(ReinlyError):
    """Reinly could not be reached or failed. The governed call was NOT made (fail closed)."""


class RateLimited(ReinlyError):
    def __init__(self, message: str, *, retry_after: float | None = None, **kwargs: Any) -> None:
        super().__init__(message, **kwargs)
        self.retry_after = retry_after


class InvalidAction(ReinlyError):
    """The action was refused as malformed (VALIDATION_ERROR, TARGET_INVALID, ...)."""

    @property
    def errors(self) -> list[dict[str, Any]]:
        value = self.payload.get("errors")
        return list(value) if isinstance(value, list) else []


class ActionRejected(ReinlyError):
    """Base: the governed call did not run because Reinly said no."""


class ActionBlocked(ActionRejected):
    """Blocked by policy or governance (POLICY_DENIED, NO_PERMISSION, GOVERNANCE_ERROR, ...)."""


class AgentSuspended(ActionRejected):
    """This agent is suspended or deactivated."""


class KillSwitchActive(AgentSuspended):
    """The global emergency stop is engaged."""


class ApprovalRejected(ActionRejected):
    @property
    def approver_reason(self) -> str | None:
        approval = self.payload.get("approval") or {}
        reason = approval.get("reason") if isinstance(approval, dict) else None
        return str(reason) if reason else None


class ApprovalTimeout(ActionRejected):
    """The approval expired, or the local wait ran out."""


class ActionCancelled(ActionRejected):
    """Cancelled by the agent or by the kill switch."""


class ExecutionError(ReinlyError):
    """The action was authorised, but executing it failed."""

    @property
    def result(self) -> dict[str, Any] | None:
        value = self.payload.get("result")
        return value if isinstance(value, dict) else None


class ExecutionFailed(ExecutionError):
    pass


class ExecutionTimeout(ExecutionError):
    pass


class GatewayRejected(ExecutionError):
    pass


# Problem Details ``code`` -> exception class (HTTP errors)
PROBLEM_CODES: dict[str, type[ReinlyError]] = {
    "AUTH_INVALID_CREDENTIALS": AuthenticationError,
    "AUTH_TOKEN_EXPIRED": AuthenticationError,
    "AUTH_MFA_REQUIRED": AuthenticationError,
    "FORBIDDEN": AuthenticationError,
    "AGENT_SUSPENDED": AgentSuspended,
    "AGENT_DEACTIVATED": AgentSuspended,
    "KILL_SWITCH_ACTIVE": KillSwitchActive,
    "RATE_LIMITED": RateLimited,
    "VALIDATION_ERROR": InvalidAction,
    "TARGET_INVALID": InvalidAction,
    "ACTION_TOO_LARGE": InvalidAction,
    "GOVERNANCE_UNAVAILABLE": GovernanceUnavailable,
    "INTERNAL_ERROR": GovernanceUnavailable,
}

# ActionStatus ``reason_code`` -> exception class (governance outcomes)
REASON_CODES: dict[str, type[ReinlyError]] = {
    "POLICY_DENIED": ActionBlocked,
    "PROHIBITED_PATTERN": ActionBlocked,
    "NO_PERMISSION": ActionBlocked,
    "GATEWAY_MODE_REQUIRED": ActionBlocked,
    "GOVERNANCE_ERROR": ActionBlocked,
    "AGENT_SUSPENDED": AgentSuspended,
    "KILL_SWITCH_ACTIVE": KillSwitchActive,
    "APPROVAL_REJECTED": ApprovalRejected,
    "APPROVAL_EXPIRED": ApprovalTimeout,
    "CANCELLED_BY_AGENT": ActionCancelled,
    "CANCELLED_BY_KILL_SWITCH": ActionCancelled,
    "EXECUTION_FAILED": ExecutionFailed,
    "EXECUTOR_UNAVAILABLE": ExecutionFailed,
    "EXECUTION_TIMEOUT": ExecutionTimeout,
    "GATEWAY_REJECTED": GatewayRejected,
}


def from_problem(status: int, problem: dict[str, Any], request_id: str | None) -> ReinlyError:
    code = str(problem.get("code") or "")
    message = str(problem.get("detail") or problem.get("title") or f"HTTP {status}")
    cls = PROBLEM_CODES.get(code)
    if cls is None:
        cls = GovernanceUnavailable if status >= 500 else ReinlyError
    kwargs: dict[str, Any] = {
        "code": code or None,
        "action_id": problem.get("action_id"),
        "request_id": request_id or problem.get("request_id"),
        "payload": problem,
    }
    if cls is RateLimited:
        retry = problem.get("retry_after")
        return RateLimited(message, retry_after=float(retry) if retry else None, **kwargs)
    return cls(message, **kwargs)


def from_status(status: dict[str, Any]) -> ReinlyError:
    """Exception for an ActionStatus that ended without running."""
    code = str(status.get("reason_code") or "")
    decision = status.get("decision") or {}
    message = (decision.get("message") if isinstance(decision, dict) else None) or (
        f"action {status.get('status')} ({code or 'no reason'})"
    )
    cls = REASON_CODES.get(
        code, ActionBlocked if status.get("status") == "blocked" else ReinlyError
    )
    return cls(str(message), code=code or None, action_id=status.get("action_id"), payload=status)
