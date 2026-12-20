"""Reinly Python SDK: govern your AI agent's actions.

    from reinly import Reinly, actions

    reinly = Reinly.from_env()          # REINLY_BASE_URL and REINLY_API_KEY
    status = reinly.run(actions.terminal(["pytest", "-q"]))

See docs/sdk/quickstart.md.
"""

from reinly import actions
from reinly._version import __version__
from reinly.actions import Action
from reinly.aio import AsyncReinly
from reinly.client import Reinly, Section, raise_for_outcome, register_agent
from reinly.config import ReinlyConfig
from reinly.errors import (
    ActionBlocked,
    ActionCancelled,
    ActionRejected,
    AgentSuspended,
    ApprovalRejected,
    ApprovalTimeout,
    AuthenticationError,
    ConfigurationError,
    ExecutionError,
    ExecutionFailed,
    ExecutionTimeout,
    GatewayRejected,
    GovernanceUnavailable,
    InvalidAction,
    KillSwitchActive,
    RateLimited,
    ReinlyError,
)
from reinly.models import ActionStatus, ApprovalSummary, Decision

__all__ = [
    "Action",
    "ActionBlocked",
    "ActionCancelled",
    "ActionRejected",
    "ActionStatus",
    "AgentSuspended",
    "ApprovalRejected",
    "ApprovalSummary",
    "ApprovalTimeout",
    "AsyncReinly",
    "AuthenticationError",
    "ConfigurationError",
    "Decision",
    "ExecutionError",
    "ExecutionFailed",
    "ExecutionTimeout",
    "GatewayRejected",
    "GovernanceUnavailable",
    "InvalidAction",
    "KillSwitchActive",
    "RateLimited",
    "Reinly",
    "ReinlyConfig",
    "ReinlyError",
    "Section",
    "__version__",
    "actions",
    "raise_for_outcome",
    "register_agent",
]
