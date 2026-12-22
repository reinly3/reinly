"""Risk configuration versions and assessments against the database (7.2.6, 7.1.11).

* The tenant points at its current risk configuration version. Every change creates a
  new immutable version and a ``risk_config.changed`` audit entry (who, from, to, note).
* A tenant with no stored version uses the packaged default (version 1). The first change
  stores that default as version 1 first, so history always starts from it.
* Parsed configurations are cached per version id; the current id is read per request.
* Assessment errors propagate. Callers turn them into a block (fail closed).
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Action
from reinly_server.agents.models import Agent
from reinly_server.audit.service import AuditService
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.errors import ConflictError, ErrorCode, NotFoundError, ReinlyError
from reinly_server.core.ids import new_id
from reinly_server.core.repository import Service
from reinly_server.policies.models import Target
from reinly_server.risk.config import (
    RiskConfig,
    RiskConfigError,
    default_config,
    default_content,
    parse_config,
)
from reinly_server.risk.engine import Assessment, assess
from reinly_server.risk.features import AgentStats, RiskContext
from reinly_server.risk.models import RiskConfigVersion
from reinly_server.tenancy.models import Tenant

CACHE_SIZE = 64
_cache: OrderedDict[str, RiskConfig] = OrderedDict()
DENIED_STATUSES = ("rejected", "blocked")
MIN_ACTIONS_FOR_DENIAL_RATE = 5
MIN_ACTIONS_FOR_RATE_RATIO = 20


class RiskConfigInvalidError(ReinlyError):
    code = ErrorCode.VALIDATION_ERROR

    def __init__(self, error: RiskConfigError) -> None:
        errors = [
            {"pointer": "/content" + e["pointer"], "message": e["message"]} for e in error.errors
        ]
        super().__init__(f"invalid risk configuration: {error}", errors=errors)


@dataclass(frozen=True)
class ConfigView:
    version: int
    content: dict[str, Any]
    change_note: str | None
    created_by: str | None
    created_at: datetime


def _now() -> datetime:
    return datetime.now(UTC)


def _config_of(row: RiskConfigVersion | None) -> RiskConfig:
    """The parsed config of a stored version (cached per version id), or the default."""
    if row is None:
        return default_config()
    cached = _cache.get(row.id)
    if cached is not None:
        _cache.move_to_end(row.id)
        return cached
    config = parse_config(row.content, version=row.version)  # stored ones were validated
    _cache[row.id] = config
    while len(_cache) > CACHE_SIZE:
        _cache.popitem(last=False)
    return config


class RiskService(Service):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)
        self.audit = AuditService(session)

    # ================================================================ configuration

    async def _current_row(self, tenant_id: str) -> RiskConfigVersion | None:
        rcv_id = await self.session.scalar(
            select(Tenant.current_risk_config_version_id).where(Tenant.id == tenant_id)
        )
        return await self.session.get(RiskConfigVersion, rcv_id) if rcv_id else None

    async def current_config(self, tenant_id: str) -> RiskConfig:
        return _config_of(await self._current_row(tenant_id))

    async def current_for_decision(self, tenant_id: str) -> tuple[str, RiskConfig]:
        """The current version's id and config, storing the default as version 1 if needed.

        Decisions reference the risk configuration version they used (NFR-12), so the
        default must exist as a row before the first decision.
        """
        row = await self._current_row(tenant_id)
        if row is None:
            tenant = await self.session.scalar(
                select(Tenant).where(Tenant.id == tenant_id).with_for_update()
            )
            if tenant is None:
                raise NotFoundError("tenant not found")
            row = await self._current_row(tenant_id)  # another request may have stored it
            if row is None:
                row = await self._store(tenant_id, 1, default_content(),
                                        "default risk configuration", None, _now())  # fmt: skip
                tenant.current_risk_config_version_id = row.id
                await self.session.flush()
        return row.id, _config_of(row)  # no second read of the tenant row (18.8)

    async def get(self, tenant_id: str) -> ConfigView:
        row = await self._current_row(tenant_id)
        if row is None:
            tenant = await self.session.get(Tenant, tenant_id)
            if tenant is None:
                raise NotFoundError("tenant not found")
            return ConfigView(1, default_content(), "default risk configuration", None,
                              tenant.created_at)  # fmt: skip
        return ConfigView(row.version, row.content, row.change_note, row.created_by,
                          row.created_at)  # fmt: skip

    async def update(
        self, actor: AdminPrincipal, if_match: str, content: dict[str, Any], change_note: str
    ) -> ConfigView:
        tenant = await self.session.scalar(
            select(Tenant).where(Tenant.id == actor.tenant_id).with_for_update()
        )
        if tenant is None:
            raise NotFoundError("tenant not found")
        current = await self._current_row(actor.tenant_id)
        current_version = current.version if current else 1
        if if_match.strip().strip('"') != str(current_version):
            raise ConflictError(
                f"risk configuration is at version {current_version}, not {if_match}"
            )
        try:
            parse_config(content)
        except RiskConfigError as error:
            raise RiskConfigInvalidError(error) from error
        now = _now()
        if current is None:  # keep the default as version 1 so history starts there
            current = await self._store(actor.tenant_id, 1, default_content(),
                                        "default risk configuration", None, now)  # fmt: skip
        number = current.version + 1
        stored = dict(content)
        metadata = dict(stored.get("metadata") or {})
        metadata["version"] = number
        stored["metadata"] = metadata
        row = await self._store(actor.tenant_id, number, stored, change_note, actor.user_id, now)
        tenant.current_risk_config_version_id = row.id
        await self.session.flush()
        await self.audit.record(
            tenant_id=actor.tenant_id,
            event_type="risk_config.changed",
            actor_type="user",
            actor_id=actor.user_id,
            subject_type="risk_config",
            subject_id=row.id,
            data={"from_version": current.version, "to_version": number,
                  "change_note": change_note},
        )  # fmt: skip
        return ConfigView(row.version, row.content, row.change_note, row.created_by,
                          row.created_at)  # fmt: skip

    async def _store(
        self,
        tenant_id: str,
        number: int,
        content: dict[str, Any],
        note: str | None,
        user_id: str | None,
        now: datetime,
    ) -> RiskConfigVersion:
        row = RiskConfigVersion(
            id=new_id("rcv"), tenant_id=tenant_id, version=number, content=content,
            change_note=note, created_by=user_id, created_at=now,
        )  # fmt: skip
        self.session.add(row)
        await self.session.flush()
        return row

    # ================================================================ assessment inputs

    async def agent_stats(self, agent: Agent, now: datetime | None = None) -> AgentStats:
        """Behaviour features from the agent's recent actions (7.1.11)."""
        now = now or _now()
        hour = now - timedelta(hours=1)
        day = now - timedelta(hours=24)
        five = now - timedelta(minutes=5)
        row = (
            await self.session.execute(
                select(
                    func.count().filter(Action.received_at >= hour),
                    func.count().filter(
                        Action.received_at >= hour, Action.status.in_(DENIED_STATUSES)
                    ),
                    func.count().filter(Action.received_at >= five),
                    func.count(),
                ).where(Action.agent_id == agent.id, Action.received_at >= day)
            )
        ).one()
        last_hour, denied, last_five, last_day = (int(v or 0) for v in row)
        denial_rate = denied / last_hour if last_hour >= MIN_ACTIONS_FOR_DENIAL_RATE else None
        rate_ratio = None
        if last_day >= MIN_ACTIONS_FOR_RATE_RATIO:
            usual = last_day / (24 * 12)  # actions per 5 minutes over the day
            rate_ratio = last_five / usual
        age = (now - agent.created_at).total_seconds() / 3600
        return AgentStats(denial_rate, rate_ratio, age)

    async def target_facts(self, tenant_id: str, resource: str) -> dict[str, Any]:
        """Registered HTTP hosts, file roots mounted at "/", protected branches of the repo."""
        rows = (
            await self.session.execute(
                select(Target.kind, Target.name, Target.config).where(
                    Target.tenant_id == tenant_id, Target.kind.in_(("http", "file", "git"))
                )
            )
        ).all()
        hosts = frozenset(name.lower() for kind, name, _ in rows if kind == "http")
        system_roots = {"root", "system"} | {
            name
            for kind, name, config in rows
            if kind == "file" and (config.get("system") is True or config.get("host_path") == "/")
        }
        facts: dict[str, Any] = {"registered_hosts": hosts, "system_roots": frozenset(system_roots)}
        repo = resource.split(":", 2)[1] if resource.startswith("git:") else None
        for kind, name, config in rows:
            branches = config.get("protected_branches")
            if kind == "git" and name == repo and isinstance(branches, list) and branches:
                facts["protected_branches"] = tuple(str(b) for b in branches)
        return facts

    async def assess(
        self,
        tenant_id: str,
        agent: Agent,
        *,
        action_type: str,
        target: dict[str, Any],
        parameters: dict[str, Any],
        resource: str,
        environment: str | None,
        sensitivity: str | None,
        enforcement_mode: str,
        config: RiskConfig | None = None,
    ) -> Assessment:
        config = config or await self.current_config(tenant_id)
        context = RiskContext(
            type=action_type,
            target=target,
            parameters=parameters,
            resource=resource,
            environment=environment,
            sensitivity=sensitivity,
            enforcement_mode=enforcement_mode,
            agent=await self.agent_stats(agent),
            **await self.target_facts(tenant_id, resource),
        )
        return assess(context, config)
