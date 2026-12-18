"""The evaluation step of the proposal flow, as a pluggable interface.

Policy (Phase 6), risk scoring (Phase 7) and the decision engine (Phase 8) are not built
yet. Until they are, :class:`UnavailableEvaluator` is used: it never allows anything, so
every proposal ends ``blocked`` with ``GOVERNANCE_ERROR`` (fail closed,
04-failure-modes.md). Phase 8 provides the real evaluator through the container.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Outcome = Literal["allow", "require_approval", "require_flagged_approval", "deny"]
Category = Literal["LOW", "MEDIUM", "HIGH", "PROHIBITED"]


class EvaluationUnavailableError(Exception):
    """The action can't be evaluated (engine missing, failing or too slow)."""


@dataclass(frozen=True)
class EvaluationRequest:
    tenant_id: str
    agent_id: str
    action_id: str
    hashed_payload: dict[str, Any]
    resource: str
    enforcement_mode: str
    delegation_chain: tuple[str, ...]


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    category: Category
    risk_score: int
    reason_code: str | None = None
    message: str | None = None
    matched_rules: list[dict[str, Any]] = field(default_factory=list)
    risk_explanation: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not 0 <= self.risk_score <= 100:
            raise ValueError("risk_score must be 0-100")


class Evaluator(Protocol):
    async def evaluate(self, request: EvaluationRequest) -> Decision: ...


class UnavailableEvaluator:
    """No decision engine yet: refuse to evaluate, so the action is blocked."""

    async def evaluate(self, request: EvaluationRequest) -> Decision:
        raise EvaluationUnavailableError("no decision engine is configured")
