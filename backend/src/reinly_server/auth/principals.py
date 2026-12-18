"""Authenticated callers, as seen by route handlers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

UserRole = Literal["superadmin", "approver", "auditor"]


@dataclass(frozen=True)
class AdminPrincipal:
    user_id: str
    tenant_id: str
    role: UserRole
    session_id: str


@dataclass(frozen=True)
class AgentPrincipal:
    agent_id: str
    tenant_id: str
    credential_id: str
