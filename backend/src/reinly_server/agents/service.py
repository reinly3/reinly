"""Agent registry (tasks 4.1.1-4.1.8): registration, updates, status, keys, agent teams.

Rules (05-multi-agent-identity.md):

* Agents are never deleted; ``deactivated`` is final and keeps the history.
* Status flows down: suspending or deactivating an agent suspends its active descendants.
  Resuming an agent does not resume its descendants.
* A child is created under an **active** parent; trees are at most 3 levels deep.
* API keys are shown once, stored as an HMAC, and can be revoked immediately or after an
  overlap (rotation). A deactivated agent's keys are all revoked.

Every change writes an audit entry in the same transaction.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.agents.models import MAX_DEPTH, Agent, AgentCredential
from reinly_server.agents.repository import AgentRepository, CredentialRepository
from reinly_server.agents.schemas import AgentCreate, AgentUpdate, KeyCreateRequest
from reinly_server.audit.service import AuditService
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.auth.repository import UserRepository
from reinly_server.core.errors import ConflictError, NotFoundError, ValidationFailedError
from reinly_server.core.ids import is_valid_id, new_id
from reinly_server.core.repository import Service
from reinly_server.core.security import ApiKeyHasher, NewApiKey
from reinly_server.events.service import EventService
from reinly_server.policies.service import PolicyService

MAX_PREFIX_ATTEMPTS = 5


@dataclass(frozen=True)
class IssuedKey:
    credential: AgentCredential
    secret: str


def encode_cursor(agent_id: str) -> str:
    return base64.urlsafe_b64encode(agent_id.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> str:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = base64.urlsafe_b64decode(padded.encode()).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise ValidationFailedError("invalid cursor") from exc
    if not is_valid_id(value, "agt"):
        raise ValidationFailedError("invalid cursor")
    return value


def _now() -> datetime:
    return datetime.now(UTC)


class AgentService(Service):
    def __init__(self, session: AsyncSession, api_keys: ApiKeyHasher) -> None:
        super().__init__(session)
        self.agents = AgentRepository(session)
        self.credentials = CredentialRepository(session)
        self.users = UserRepository(session)
        self.audit = AuditService(session)
        self.events = EventService(session)
        self.api_keys = api_keys
        self._pending_events: list[dict[str, Any]] = []
        self.last_stopped: list[str] = []  # agents stopped by the last suspend/deactivate

    # ------------------------------------------------------------ queries

    async def get(self, tenant_id: str, agent_id: str, *, lock: bool = False) -> Agent:
        agent = await self.agents.get_in_tenant(tenant_id, agent_id, lock=lock)
        if agent is None:
            raise NotFoundError(f"agent {agent_id} not found")
        return agent

    async def list_agents(
        self,
        tenant_id: str,
        *,
        limit: int,
        cursor: str | None,
        status: str | None,
        root_id: str | None,
        query: str | None,
    ) -> tuple[Sequence[Agent], str | None]:
        after = decode_cursor(cursor) if cursor else None
        rows = await self.agents.search(
            tenant_id, limit=limit, after_id=after, status=status, root_id=root_id, query=query
        )
        page = rows[:limit]
        next_cursor = encode_cursor(page[-1].id) if len(rows) > limit and page else None
        return page, next_cursor

    async def list_keys(self, tenant_id: str, agent_id: str) -> Sequence[AgentCredential]:
        await self.get(tenant_id, agent_id)
        return await self.credentials.for_agent(tenant_id, agent_id)

    # ------------------------------------------------------------ registration

    async def register(self, actor: AdminPrincipal, data: AgentCreate) -> tuple[Agent, IssuedKey]:
        tenant_id = actor.tenant_id
        owner_id = data.owner_user_id or actor.user_id
        await self._require_active_user(tenant_id, owner_id, pointer="/owner_user_id")
        if await self.agents.get_by_name(tenant_id, data.name) is not None:
            raise ConflictError(f"an agent named {data.name!r} already exists")

        agent_id = new_id("agt")
        root_id, depth = agent_id, 0
        if data.parent_id is not None:
            parent = await self.agents.get_in_tenant(tenant_id, data.parent_id, lock=True)
            if parent is None:
                raise ValidationFailedError(
                    "parent agent not found",
                    errors=[{"pointer": "/parent_id", "message": "not found"}],
                )
            if parent.status != "active":
                raise ConflictError(f"parent agent is {parent.status}")
            if parent.depth >= MAX_DEPTH:
                raise ValidationFailedError(
                    f"agent teams are at most {MAX_DEPTH + 1} levels deep",
                    errors=[{"pointer": "/parent_id", "message": "too deep"}],
                )
            root_id, depth = parent.root_id, parent.depth + 1

        now = _now()
        agent = Agent(
            id=agent_id,
            tenant_id=tenant_id,
            name=data.name,
            description=data.description,
            owner_user_id=owner_id,
            parent_id=data.parent_id,
            root_id=root_id,
            depth=depth,
            status="active",
            enforcement_mode=data.enforcement_mode,
            max_advisory_category=data.max_advisory_category,
            framework=data.framework,
            framework_version=data.framework_version,
            tags=list(data.tags),
            metadata_={},
            created_by=actor.user_id,
            created_at=now,
            updated_at=now,
        )
        try:
            await self.agents.add(agent)
        except IntegrityError as exc:  # concurrent registration with the same name
            raise ConflictError(f"an agent named {data.name!r} already exists") from exc
        key = await self._issue_key(agent, expires_at=None, now=now)
        if data.roles:
            await PolicyService(self.session).set_agent_roles(
                tenant_id, actor.user_id, agent, data.roles
            )
        await self.audit.record(
            tenant_id=tenant_id,
            event_type="agent.registered",
            actor_type="user",
            actor_id=actor.user_id,
            subject_type="agent",
            subject_id=agent.id,
            data={
                "name": agent.name,
                "owner_user_id": owner_id,
                "parent_id": agent.parent_id,
                "root_id": agent.root_id,
                "enforcement_mode": agent.enforcement_mode,
                "framework": agent.framework,
                "roles": sorted(data.roles),
                "key_id": key.credential.id,
                "key_prefix": key.credential.key_prefix,
            },
        )
        await self.events.emit(
            tenant_id=tenant_id,
            event_type="agent.registered",
            data={"agent_id": agent.id, "name": agent.name, "parent_id": agent.parent_id},
        )
        return agent, key

    # ------------------------------------------------------------ updates

    async def update(self, actor: AdminPrincipal, agent_id: str, data: AgentUpdate) -> Agent:
        agent = await self.get(actor.tenant_id, agent_id, lock=True)
        if agent.status == "deactivated":
            raise ConflictError("a deactivated agent can't be changed")
        changes = data.changes()
        if "owner_user_id" in changes:
            await self._require_active_user(
                actor.tenant_id, changes["owner_user_id"], pointer="/owner_user_id"
            )
        before: dict[str, Any] = {}
        for name, value in changes.items():
            before[name] = getattr(agent, name)
            setattr(agent, name, value)
        agent.updated_at = _now()
        await self.session.flush()
        await self.audit.record(
            tenant_id=actor.tenant_id,
            event_type="agent.updated",
            actor_type="user",
            actor_id=actor.user_id,
            subject_type="agent",
            subject_id=agent.id,
            data={"before": before, "after": changes},
        )
        return agent

    # ------------------------------------------------------------ status

    async def deactivate(self, actor: AdminPrincipal, agent_id: str, reason: str) -> Agent:
        agent = await self.get(actor.tenant_id, agent_id, lock=True)
        if agent.status == "deactivated":
            raise ConflictError("agent is already deactivated")
        now = _now()
        previous = agent.status
        self._set_status(agent, "deactivated", reason, actor.user_id, now)
        revoked = await self.credentials.revoke_for_agent(actor.tenant_id, agent.id, now)
        cascaded = await self._suspend_descendants(actor, agent, reason, now)
        self.last_stopped = [agent.id, *cascaded]
        await self.audit.record(
            tenant_id=actor.tenant_id,
            event_type="agent.deactivated",
            actor_type="user",
            actor_id=actor.user_id,
            subject_type="agent",
            subject_id=agent.id,
            data={
                "reason": reason,
                "previous_status": previous,
                "revoked_key_ids": revoked,
                "suspended_descendants": cascaded,
            },
        )
        await self._flush_status_events()
        return agent

    async def suspend(self, actor: AdminPrincipal, agent_id: str, reason: str) -> Agent:
        """Suspend an agent and its active descendants. ``last_stopped`` lists them all."""
        agent = await self.get(actor.tenant_id, agent_id, lock=True)
        if agent.status == "deactivated":
            raise ConflictError("agent is deactivated")
        now = _now()
        if agent.status != "suspended":
            self._set_status(agent, "suspended", reason, actor.user_id, now)
        cascaded = await self._suspend_descendants(actor, agent, reason, now)
        self.last_stopped = [agent.id, *cascaded]
        await self.audit.record(
            tenant_id=actor.tenant_id,
            event_type="agent.suspended",
            actor_type="user",
            actor_id=actor.user_id,
            subject_type="agent",
            subject_id=agent.id,
            data={"reason": reason, "suspended_descendants": cascaded},
        )
        await self._flush_status_events()
        return agent

    async def resume(self, actor: AdminPrincipal, agent_id: str, reason: str) -> Agent:
        """Resume one agent. Descendants stay suspended (rule 3). Refused under a stopped parent."""
        agent = await self.get(actor.tenant_id, agent_id, lock=True)
        if agent.status != "suspended":
            raise ConflictError(f"agent is {agent.status}, not suspended")
        if agent.parent_id is not None:
            parent = await self.get(actor.tenant_id, agent.parent_id)
            if parent.status != "active":
                raise ConflictError(f"parent agent is {parent.status}; resume it first")
        self._set_status(agent, "active", reason, actor.user_id, _now())
        await self.audit.record(
            tenant_id=actor.tenant_id,
            event_type="agent.resumed",
            actor_type="user",
            actor_id=actor.user_id,
            subject_type="agent",
            subject_id=agent.id,
            data={"reason": reason},
        )
        await self._flush_status_events()
        return agent

    # ------------------------------------------------------------ keys

    async def create_key(
        self, actor: AdminPrincipal, agent_id: str, request: KeyCreateRequest
    ) -> IssuedKey:
        agent = await self.get(actor.tenant_id, agent_id, lock=True)
        if agent.status == "deactivated":
            raise ConflictError("a deactivated agent can't get new keys")
        now = _now()
        if request.expires_at is not None:
            if request.expires_at.tzinfo is None:
                raise ValidationFailedError(
                    "expires_at needs a time zone",
                    errors=[{"pointer": "/expires_at", "message": "missing time zone"}],
                )
            if request.expires_at <= now:
                raise ValidationFailedError(
                    "expires_at must be in the future",
                    errors=[{"pointer": "/expires_at", "message": "in the past"}],
                )
        key = await self._issue_key(agent, expires_at=request.expires_at, now=now)
        revoked: list[str] = []
        if request.revoke_existing_after_seconds is not None:
            revoke_at = now + timedelta(seconds=request.revoke_existing_after_seconds)
            revoked = await self.credentials.revoke_for_agent(
                actor.tenant_id, agent.id, revoke_at, except_id=key.credential.id
            )
        await self.audit.record(
            tenant_id=actor.tenant_id,
            event_type="agent.key_created",
            actor_type="user",
            actor_id=actor.user_id,
            subject_type="agent",
            subject_id=agent.id,
            data={
                "key_id": key.credential.id,
                "key_prefix": key.credential.key_prefix,
                "expires_at": request.expires_at.isoformat() if request.expires_at else None,
                "revoke_existing_after_seconds": request.revoke_existing_after_seconds,
                "revoked_key_ids": revoked,
            },
        )
        return key

    async def revoke_key(self, actor: AdminPrincipal, agent_id: str, key_id: str) -> None:
        await self.get(actor.tenant_id, agent_id, lock=True)
        credential = await self.credentials.get_for_agent(actor.tenant_id, agent_id, key_id)
        if credential is None:
            raise NotFoundError(f"key {key_id} not found")
        now = _now()
        if credential.revoked_at is None or credential.revoked_at > now:
            credential.revoked_at = now
            await self.session.flush()
        await self.audit.record(
            tenant_id=actor.tenant_id,
            event_type="agent.key_revoked",
            actor_type="user",
            actor_id=actor.user_id,
            subject_type="agent",
            subject_id=agent_id,
            data={"key_id": key_id, "key_prefix": credential.key_prefix},
        )

    # ------------------------------------------------------------ helpers

    async def _issue_key(
        self, agent: Agent, *, expires_at: datetime | None, now: datetime
    ) -> IssuedKey:
        new_key: NewApiKey | None = None
        for _ in range(MAX_PREFIX_ATTEMPTS):  # the 12-character prefix must be unique
            candidate = self.api_keys.generate()
            if not await self.credentials.prefix_exists(candidate.prefix):
                new_key = candidate
                break
        if new_key is None:
            raise ConflictError("could not generate a unique key prefix; try again")
        credential = AgentCredential(
            id=new_id("key"),
            tenant_id=agent.tenant_id,
            agent_id=agent.id,
            key_prefix=new_key.prefix,
            key_hash=new_key.digest,
            created_at=now,
            expires_at=expires_at,
            revoked_at=None,
            last_used_at=None,
        )
        await self.credentials.add(credential)
        return IssuedKey(credential=credential, secret=new_key.secret)

    async def _require_active_user(self, tenant_id: str, user_id: str, *, pointer: str) -> None:
        user = await self.users.get_in_tenant(tenant_id, user_id)
        if user is None or user.status != "active":
            raise ValidationFailedError(
                "owner must be an active user",
                errors=[{"pointer": pointer, "message": "unknown or disabled user"}],
            )

    def _set_status(
        self,
        agent: Agent,
        status: str,
        reason: str,
        user_id: str | None,
        now: datetime,
        *,
        cascade_from: str | None = None,
    ) -> None:
        agent.status = status
        agent.status_reason = reason
        agent.status_changed_by = user_id
        agent.status_changed_at = now
        agent.updated_at = now
        self._pending_events.append(
            {
                "tenant_id": agent.tenant_id,
                "agent_id": agent.id,
                "status": status,
                "reason": reason,
                "changed_by": user_id,
                "cascade_from": cascade_from,
            }
        )

    async def _flush_status_events(self) -> None:
        """Queue ``agent.status_changed`` (tenant feed and the agent's control stream)."""
        pending, self._pending_events = self._pending_events, []
        for event in pending:
            tenant_id = event.pop("tenant_id")
            await self.events.emit(
                tenant_id=tenant_id,
                event_type="agent.status_changed",
                agent_id=event["agent_id"],
                data=event,
            )

    async def _suspend_descendants(
        self, actor: AdminPrincipal, agent: Agent, reason: str, now: datetime
    ) -> list[str]:
        suspended: list[str] = []
        for child in await self.agents.descendants(actor.tenant_id, agent.id):
            if child.status == "active":
                self._set_status(
                    child,
                    "suspended",
                    f"cascade from {agent.id}: {reason}",
                    actor.user_id,
                    now,
                    cascade_from=agent.id,
                )
                suspended.append(child.id)
        await self.session.flush()
        return suspended


__all__ = ["AgentService", "IssuedKey", "decode_cursor", "encode_cursor"]
