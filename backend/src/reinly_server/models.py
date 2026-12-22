"""Import every ORM model so ``Base.metadata`` is complete (used by Alembic)."""

from reinly_server.actions.models import Action, Execution
from reinly_server.agents.models import Agent, AgentCredential
from reinly_server.analytics.models import AlertEvent, AlertRule, AnalyticsRefresh, ReportRun
from reinly_server.approvals.models import Approval, ApprovalDecision
from reinly_server.audit.models import AuditChainHead, AuditCheckpoint, AuditLog
from reinly_server.auth.models import User, UserSession
from reinly_server.core.db import Base
from reinly_server.costs.models import AgentBudget, BudgetAlert, LlmUsage, ModelPrice
from reinly_server.decision.models import DecisionRecord
from reinly_server.events.models import OutboxEvent
from reinly_server.integrations.models import ExportCursor, SlackMessage
from reinly_server.policies.models import (
    AgentRole,
    PolicyDocument,
    PolicyDocumentVersion,
    PolicySetVersion,
    ResourceLabel,
    Target,
)
from reinly_server.risk.models import RiskConfigVersion
from reinly_server.tenancy.models import Tenant
from reinly_server.tokens.models import ExecutionToken

__all__ = [
    "Action",
    "Agent",
    "AgentBudget",
    "AgentCredential",
    "AgentRole",
    "AlertEvent",
    "AlertRule",
    "AnalyticsRefresh",
    "Approval",
    "ApprovalDecision",
    "AuditChainHead",
    "AuditCheckpoint",
    "AuditLog",
    "Base",
    "BudgetAlert",
    "DecisionRecord",
    "Execution",
    "ExecutionToken",
    "ExportCursor",
    "LlmUsage",
    "ModelPrice",
    "OutboxEvent",
    "PolicyDocument",
    "PolicyDocumentVersion",
    "PolicySetVersion",
    "ReportRun",
    "ResourceLabel",
    "RiskConfigVersion",
    "SlackMessage",
    "Target",
    "Tenant",
    "User",
    "UserSession",
]
