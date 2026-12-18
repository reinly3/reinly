"""Action lifecycle (5.1.7) and the transition guard (5.1.8).

The ten states and the legal transitions from 02-request-lifecycle.md. The database
enforces the same table with a trigger (``reinly.action_status_transitions``); a test keeps
the two identical. The service checks here first so an illegal transition is a clear 409,
and the trigger is the second line of defence.
"""

from __future__ import annotations

from typing import Literal

from reinly_server.core.errors import ConflictError, ErrorCode

ActionStatus = Literal[
    "proposed",
    "evaluating",
    "pending_approval",
    "approved",
    "rejected",
    "blocked",
    "executing",
    "succeeded",
    "failed",
    "cancelled",
]
STATUSES: tuple[ActionStatus, ...] = (
    "proposed",
    "evaluating",
    "pending_approval",
    "approved",
    "rejected",
    "blocked",
    "executing",
    "succeeded",
    "failed",
    "cancelled",
)
FINAL: frozenset[str] = frozenset({"rejected", "blocked", "succeeded", "failed", "cancelled"})

TRANSITIONS: frozenset[tuple[str, str]] = frozenset(
    {
        ("proposed", "evaluating"),
        ("proposed", "blocked"),
        ("evaluating", "blocked"),
        ("evaluating", "approved"),
        ("evaluating", "pending_approval"),
        ("pending_approval", "approved"),
        ("pending_approval", "rejected"),
        ("pending_approval", "cancelled"),
        ("approved", "executing"),
        ("approved", "cancelled"),
        ("approved", "rejected"),
        ("executing", "succeeded"),
        ("executing", "failed"),
        ("executing", "cancelled"),
    }
)

# Reason codes (11-errors-and-exceptions.md; OpenAPI ReasonCode).
REASON_CODES: frozenset[str] = frozenset(
    {
        "POLICY_DENIED",
        "PROHIBITED_PATTERN",
        "NO_PERMISSION",
        "AGENT_SUSPENDED",
        "KILL_SWITCH_ACTIVE",
        "GATEWAY_MODE_REQUIRED",
        "GOVERNANCE_ERROR",
        "APPROVAL_REJECTED",
        "APPROVAL_EXPIRED",
        "CANCELLED_BY_AGENT",
        "CANCELLED_BY_KILL_SWITCH",
        "EXECUTION_FAILED",
        "EXECUTION_TIMEOUT",
        "EXECUTOR_UNAVAILABLE",
        "GATEWAY_REJECTED",
    }
)


class IllegalTransitionError(ConflictError):
    code = ErrorCode.CONFLICT


def is_final(status: str) -> bool:
    return status in FINAL


def check_transition(current: str, target: str) -> None:
    """Raise :class:`IllegalTransitionError` unless ``current -> target`` is legal."""
    if (current, target) not in TRANSITIONS:
        raise IllegalTransitionError(f"action can't go from {current} to {target}")
