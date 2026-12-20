"""Responses from the API as small typed objects (parsed leniently: unknown keys kept)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

TERMINAL = frozenset({"rejected", "blocked", "succeeded", "failed", "cancelled"})
WAITING = frozenset({"proposed", "evaluating", "pending_approval", "executing"})


@dataclass(frozen=True)
class Decision:
    outcome: str
    category: str
    risk_score: int
    reason_code: str | None = None
    message: str | None = None
    matched_rules: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def parse(cls, data: dict[str, Any] | None) -> Decision | None:
        if not data:
            return None
        return cls(
            outcome=str(data.get("outcome")),
            category=str(data.get("category")),
            risk_score=int(data.get("risk_score") or 0),
            reason_code=data.get("reason_code"),
            message=data.get("message"),
            matched_rules=list(data.get("matched_rules") or []),
        )


@dataclass(frozen=True)
class ApprovalSummary:
    approval_id: str
    status: str
    flagged: bool
    required_approvals: int
    approvals_received: int
    expires_at: str
    reason: str | None = None

    @classmethod
    def parse(cls, data: dict[str, Any] | None) -> ApprovalSummary | None:
        if not data:
            return None
        return cls(
            approval_id=str(data.get("approval_id")),
            status=str(data.get("status")),
            flagged=bool(data.get("flagged")),
            required_approvals=int(data.get("required_approvals") or 1),
            approvals_received=int(data.get("approvals_received") or 0),
            expires_at=str(data.get("expires_at")),
            reason=data.get("reason"),
        )


@dataclass(frozen=True)
class ActionStatus:
    action_id: str
    status: str
    reason_code: str | None
    action_hash: str
    enforcement_mode: str
    decision: Decision | None
    approval: ApprovalSummary | None
    result: dict[str, Any] | None
    raw: dict[str, Any]

    @classmethod
    def parse(cls, data: dict[str, Any]) -> ActionStatus:
        return cls(
            action_id=str(data.get("action_id")),
            status=str(data.get("status")),
            reason_code=data.get("reason_code"),
            action_hash=str(data.get("action_hash", "")),
            enforcement_mode=str(data.get("enforcement_mode", "gateway")),
            decision=Decision.parse(data.get("decision")),
            approval=ApprovalSummary.parse(data.get("approval")),
            result=data.get("result"),
            raw=data,
        )

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL

    @property
    def is_waiting(self) -> bool:
        return self.status in WAITING

    @property
    def approved(self) -> bool:
        """Authorised and not run yet (advisory: the agent runs it now)."""
        return self.status == "approved"
