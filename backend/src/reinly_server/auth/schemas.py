"""Request and response bodies (docs/architecture/api/openapi.yaml, tag admin-auth/agent-auth)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from reinly_server.auth.models import User


class AgentTokenResponse(BaseModel):
    access_token: str
    token_type: Literal["Bearer"] = "Bearer"  # noqa: S105 - token type name
    expires_in: int = Field(le=900)
    agent_id: str


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=1024)


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(min_length=1, max_length=512)


class UserOut(BaseModel):
    user_id: str
    email: str
    display_name: str
    role: Literal["superadmin", "approver", "auditor"]
    status: Literal["active", "disabled"]
    last_login_at: datetime | None = None

    @classmethod
    def of(cls, user: User) -> UserOut:
        return cls(
            user_id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=user.role,  # type: ignore[arg-type]
            status=user.status,  # type: ignore[arg-type]
            last_login_at=user.last_login_at,
        )


class AdminTokens(BaseModel):
    access_token: str
    refresh_token: str
    expires_in: int
    user: UserOut
