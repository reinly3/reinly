"""The evaluation step of the proposal flow, as a pluggable interface.

The real evaluator is :class:`reinly_server.decision.engine.DecisionEngine` (Phase 8). Tests
and deployments may plug in another one through the container. :class:`UnavailableEvaluator`
never allows anything: every proposal it sees ends ``blocked`` with ``GOVERNANCE_ERROR``
(fail closed, 04-failure-modes.md).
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
    # Set by the decision engine; a decision without both versions is recorded in the audit
    # log only (plugged-in evaluators), since the decisions table needs them.
    policy_set_version_id: str | None = None
    risk_config_version_id: str | None = None
    approval: dict[str, Any] | None = None  # merged approval options for MEDIUM/HIGH
    outside_agent_roles: bool = False
    decision_id: str | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.risk_score <= 100:
            raise ValueError("risk_score must be 0-100")


class Evaluator(Protocol):
    async def evaluate(self, request: EvaluationRequest) -> Decision: ...


class UnavailableEvaluator:
    """No decision engine yet: refuse to evaluate, so the action is blocked."""

    async def evaluate(self, request: EvaluationRequest) -> Decision:
        raise EvaluationUnavailableError("no decision engine is configured")
