from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import or_, select, update
from sqlalchemy.orm import aliased

from reinly_server.agents.models import Agent, AgentCredential
from reinly_server.core.repository import MAX_PAGE_SIZE, Repository


def _like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class AgentRepository(Repository[Agent]):
    model = Agent

    async def get_in_tenant(
        self, tenant_id: str, agent_id: str, *, lock: bool = False
    ) -> Agent | None:
        stmt = select(Agent).where(Agent.id == agent_id, Agent.tenant_id == tenant_id)
        if lock:
            stmt = stmt.with_for_update()
        return await self.session.scalar(stmt)

    async def get_by_name(self, tenant_id: str, name: str) -> Agent | None:
        return await self.session.scalar(
            select(Agent).where(Agent.tenant_id == tenant_id, Agent.name == name)
        )

    async def search(
        self,
        tenant_id: str,
        *,
        limit: int,
        after_id: str | None = None,
        status: str | None = None,
        root_id: str | None = None,
        query: str | None = None,
    ) -> Sequence[Agent]:
        """One page ordered by ID (time-ordered), fetching ``limit + 1`` to detect more."""
        limit = max(1, min(limit, MAX_PAGE_SIZE))
        stmt = select(Agent).where(Agent.tenant_id == tenant_id).order_by(Agent.id).limit(limit + 1)
        if after_id is not None:
            stmt = stmt.where(Agent.id > after_id)
        if status is not None:
            stmt = stmt.where(Agent.status == status)
        if root_id is not None:
            stmt = stmt.where(Agent.root_id == root_id)
        if query:
            pattern = _like_pattern(query)
            stmt = stmt.where(
                or_(
                    Agent.name.ilike(pattern, escape="\\"),
                    Agent.description.ilike(pattern, escape="\\"),
                )
            )
        result = await self.session.scalars(stmt)
        return result.all()

    async def descendants(self, tenant_id: str, agent_id: str) -> Sequence[Agent]:
        """Children and grandchildren (the tree is at most 3 levels deep), locked for update."""
        child = aliased(Agent)
        children = select(child.id).where(child.parent_id == agent_id, child.tenant_id == tenant_id)
        stmt = (
            select(Agent)
            .where(
                Agent.tenant_id == tenant_id,
                or_(Agent.parent_id == agent_id, Agent.parent_id.in_(children)),
            )
            .order_by(Agent.depth, Agent.id)
            .with_for_update()
        )
        result = await self.session.scalars(stmt)
        return result.all()


class CredentialRepository(Repository[AgentCredential]):
    model = AgentCredential

    async def get_by_prefix(self, prefix: str) -> AgentCredential | None:
        return await self.session.scalar(
            select(AgentCredential).where(AgentCredential.key_prefix == prefix)
        )

    async def prefix_exists(self, prefix: str) -> bool:
        found = await self.session.scalar(
            select(AgentCredential.id).where(AgentCredential.key_prefix == prefix)
        )
        return found is not None

    async def for_agent(self, tenant_id: str, agent_id: str) -> Sequence[AgentCredential]:
        result = await self.session.scalars(
            select(AgentCredential)
            .where(AgentCredential.tenant_id == tenant_id, AgentCredential.agent_id == agent_id)
            .order_by(AgentCredential.id)
        )
        return result.all()

    async def get_for_agent(
        self, tenant_id: str, agent_id: str, key_id: str
    ) -> AgentCredential | None:
        return await self.session.scalar(
            select(AgentCredential).where(
                AgentCredential.id == key_id,
                AgentCredential.agent_id == agent_id,
                AgentCredential.tenant_id == tenant_id,
            )
        )

    async def revoke_for_agent(
        self,
        tenant_id: str,
        agent_id: str,
        revoked_at: datetime,
        *,
        except_id: str | None = None,
    ) -> list[str]:
        """Set ``revoked_at`` on keys that are not already revoked earlier. Returns their IDs."""
        stmt = (
            update(AgentCredential)
            .where(
                AgentCredential.tenant_id == tenant_id,
                AgentCredential.agent_id == agent_id,
                or_(
                    AgentCredential.revoked_at.is_(None),
                    AgentCredential.revoked_at > revoked_at,
                ),
            )
            .values(revoked_at=revoked_at)
            .returning(AgentCredential.id)
        )
        if except_id is not None:
            stmt = stmt.where(AgentCredential.id != except_id)
        result = await self.session.scalars(stmt)
        return list(result.all())
