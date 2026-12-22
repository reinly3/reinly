"""Request and response bodies (docs/architecture/api/openapi.yaml, tag actions)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from reinly_server.actions.lifecycle import ActionStatus

EnforcementMode = Literal["gateway", "advisory"]
ActionTypeValue = Literal[
    "file_read",
    "file_write",
    "file_modify",
    "file_delete",
    "terminal_exec",
    "db_query",
    "db_write",
    "api_call",
    "git_commit",
    "git_push",
    "other",
]
CategoryValue = Literal["LOW", "MEDIUM", "HIGH", "PROHIBITED"]


class ProposeActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Validated against action.schema.json by the service (JSON pointers in errors).
    action: dict[str, Any]
    enforcement: EnforcementMode = "gateway"
    wait_seconds: int = Field(default=30, ge=0, le=30)
    auto_execute_on_approval: bool = False
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)


class AgentReportedResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["succeeded", "failed", "timeout", "cancelled"]
    started_at: datetime
    finished_at: datetime
    exit_code: int | None = None
    http_status: int | None = Field(default=None, ge=100, le=599)
    rows_affected: int | None = Field(default=None, ge=0)
    summary: str | None = Field(default=None, max_length=4000)
    error_message: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def _times(self) -> AgentReportedResult:
        if self.started_at.tzinfo is None or self.finished_at.tzinfo is None:
            raise ValueError("started_at and finished_at need a time zone")
        if self.finished_at < self.started_at:
            raise ValueError("finished_at is before started_at")
        return self


class DecisionOut(BaseModel):
    outcome: Literal["allow", "require_approval", "require_flagged_approval", "deny"]
    category: CategoryValue
    risk_score: int
    reason_code: str | None
    message: str | None = None
    matched_rules: list[dict[str, Any]] = Field(default_factory=list)


class ExecutionResultOut(BaseModel):
    source: Literal["gateway", "agent"]
    status: Literal["succeeded", "failed", "timeout", "cancelled"]
    started_at: datetime
    finished_at: datetime
    duration_ms: int
    exit_code: int | None = None
    # What the action produced (OpenAPI ExecutionResult). The gateway truncates outputs and
    # scrubs known secret values before they are stored (19-execution-gateway.md).
    stdout: str | None = None
    stderr: str | None = None
    stdout_truncated: bool = False
    http_status: int | None = None
    response_body: Any = None
    rows: list[dict[str, Any]] | None = None
    rows_affected: int | None = None
    content: str | None = None
    error_code: str | None = None
    error_message: str | None = None


class ActionStatusOut(BaseModel):
    action_id: str
    status: ActionStatus
    reason_code: str | None
    action_hash: str
    enforcement_mode: EnforcementMode
    received_at: datetime
    decision: DecisionOut | None = None
    approval: dict[str, Any] | None = None  # approvals arrive in Phase 9
    result: ExecutionResultOut | None = None


class ActionSummaryOut(BaseModel):
    action_id: str
    agent_id: str
    agent_name: str
    type: ActionTypeValue
    resource: str
    status: ActionStatus
    reason_code: str | None
    category: CategoryValue | None
    risk_score: int | None
    approval_status: str | None = None
    enforcement_mode: EnforcementMode
    received_at: datetime
    completed_at: datetime | None


class ActionSummaryPage(BaseModel):
    items: list[ActionSummaryOut]
    next_cursor: str | None


class TimelineEntryOut(BaseModel):
    at: datetime
    event_type: str
    actor_type: Literal["agent", "user", "system"]
    actor_id: str
    detail: dict[str, Any] = Field(default_factory=dict)


class ActionDetailOut(ActionSummaryOut):
    canonical_action: dict[str, Any]
    action_hash: str
    context: dict[str, Any]
    delegation_chain: list[str]
    decision: DecisionOut | None = None
    risk_explanation: dict[str, Any] | None = None
    approval: dict[str, Any] | None = None
    result: ExecutionResultOut | None = None
    timeline: list[TimelineEntryOut]
