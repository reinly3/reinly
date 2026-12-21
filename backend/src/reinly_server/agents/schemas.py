"""Request and response bodies (docs/architecture/api/openapi.yaml, tag agents)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from reinly_server.agents.models import Agent, AgentCredential

AGENT_ID_PATTERN = r"^agt_[0-9A-HJKMNP-TV-Z]{26}$"
USER_ID_PATTERN = r"^usr_[0-9A-HJKMNP-TV-Z]{26}$"
KEY_ID_PATTERN = r"^key_[0-9A-HJKMNP-TV-Z]{26}$"

AgentName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")]
AgentIdStr = Annotated[str, StringConstraints(pattern=AGENT_ID_PATTERN)]
UserIdStr = Annotated[str, StringConstraints(pattern=USER_ID_PATTERN)]
Tag = Annotated[str, StringConstraints(min_length=1, max_length=64)]
RoleName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]
ShortText = Annotated[str, StringConstraints(max_length=64)]
EnforcementMode = Literal["gateway", "advisory"]
AdvisoryCategory = Literal["LOW", "MEDIUM", "HIGH"]
AgentStatus = Literal["active", "suspended", "deactivated"]


class AgentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: AgentName
    description: str | None = Field(default=None, max_length=2000)
    owner_user_id: UserIdStr | None = None
    parent_id: AgentIdStr | None = None
    roles: list[RoleName] = Field(default_factory=list, max_length=20)
    enforcement_mode: EnforcementMode = "gateway"
    max_advisory_category: AdvisoryCategory = "MEDIUM"
    framework: ShortText | None = None
    framework_version: ShortText | None = None
    tags: list[Tag] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _unique_lists(self) -> AgentCreate:
        if len(set(self.roles)) != len(self.roles):
            raise ValueError("roles must be unique")
        self.tags = list(dict.fromkeys(self.tags))
        return self


class AgentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(default=None, max_length=2000)
    owner_user_id: UserIdStr | None = None
    enforcement_mode: EnforcementMode | None = None
    max_advisory_category: AdvisoryCategory | None = None
    framework_version: ShortText | None = None
    tags: list[Tag] | None = Field(default=None, max_length=20)

    @model_validator(mode="before")
    @classmethod
    def _not_empty(cls, data: Any) -> Any:
        if isinstance(data, dict) and not data:
            raise ValueError("at least one field is required")
        return data

    @model_validator(mode="after")
    def _no_nulls(self) -> AgentUpdate:
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"{name} can't be null")
        if self.tags is not None:
            self.tags = list(dict.fromkeys(self.tags))
        return self

    def changes(self) -> dict[str, Any]:
        """Only the fields the caller sent."""
        return {name: getattr(self, name) for name in self.model_fields_set}


class RolesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    roles: list[RoleName] = Field(max_length=20)

    @model_validator(mode="after")
    def _unique(self) -> RolesRequest:
        if len(set(self.roles)) != len(self.roles):
            raise ValueError("roles must be unique")
        return self


class ReasonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=1000)


class KeyCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revoke_existing_after_seconds: int | None = Field(default=None, ge=0, le=604_800)
    expires_at: datetime | None = None


class AgentOut(BaseModel):
    agent_id: str
    name: str
    description: str | None
    owner_user_id: str
    parent_id: str | None
    root_id: str
    depth: int
    status: AgentStatus
    status_reason: str | None
    enforcement_mode: EnforcementMode
    max_advisory_category: AdvisoryCategory
    roles: list[str]
    framework: str | None
    framework_version: str | None
    tags: list[str]
    last_action_at: datetime | None = None
    last_bypass_self_test: dict[str, Any] | None = None
    created_at: datetime

    @classmethod
    def of(
        cls, agent: Agent, roles: list[str] | None = None, last_action_at: datetime | None = None
    ) -> AgentOut:
        return cls(
            agent_id=agent.id,
            name=agent.name,
            description=agent.description,
            owner_user_id=agent.owner_user_id,
            parent_id=agent.parent_id,
            root_id=agent.root_id,
            depth=agent.depth,
            status=agent.status,
            status_reason=agent.status_reason,
            enforcement_mode=agent.enforcement_mode,
            max_advisory_category=agent.max_advisory_category,
            roles=list(roles or []),
            framework=agent.framework,
            framework_version=agent.framework_version,
            tags=list(agent.tags),
            last_action_at=last_action_at,
            created_at=agent.created_at,
        )


class AgentRolesOut(BaseModel):
    agent: AgentOut
    warnings: list[str]


class AgentPage(BaseModel):
    items: list[AgentOut]
    next_cursor: str | None


class ApiKeyOut(BaseModel):
    key_id: str
    key_prefix: str
    created_at: datetime
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None

    @classmethod
    def of(cls, credential: AgentCredential) -> ApiKeyOut:
        return cls(
            key_id=credential.id,
            key_prefix=credential.key_prefix,
            created_at=credential.created_at,
            expires_at=credential.expires_at,
            revoked_at=credential.revoked_at,
            last_used_at=credential.last_used_at,
        )


class ApiKeyCreated(ApiKeyOut):
    api_key: str  # the full secret, returned exactly once

    @classmethod
    def with_secret(cls, credential: AgentCredential, secret: str) -> ApiKeyCreated:
        return cls(**ApiKeyOut.of(credential).model_dump(), api_key=secret)


class AgentCreated(BaseModel):
    agent: AgentOut
    api_key: ApiKeyCreated


class AgentSelf(BaseModel):
    agent_id: str
    name: str
    status: AgentStatus
    enforcement_mode: EnforcementMode
    global_kill_switch_engaged: bool
    roles: list[str]
