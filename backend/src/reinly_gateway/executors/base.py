"""Executor plugin interface (10.1.4-10.1.6).

An executor receives the **stored** canonical action (never anything from the agent at
execution time), re-validates its target against the gateway's own configuration, runs it
with limits, and returns an :class:`Outcome`. It raises:

* :class:`Refused` when the target or command isn't allowed (-> ``GATEWAY_REJECTED``);
* :class:`Unavailable` when the gateway isn't set up for it (-> ``EXECUTOR_UNAVAILABLE``).

Output is capped and scrubbed of injected secrets before it leaves the gateway.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from reinly_gateway.config import GatewaySettings
    from reinly_gateway.vault import Vault

Status = Literal["succeeded", "failed", "timeout", "cancelled"]


class Refused(Exception):  # noqa: N818
    """The action's target or content is not allowed here."""


class Unavailable(Exception):  # noqa: N818
    """The gateway has no executor, configuration or credential for this target."""


@dataclass
class ExecutionContext:
    tenant_id: str
    agent_id: str
    action_id: str
    type: str
    target: dict[str, Any]
    parameters: dict[str, Any]
    settings: GatewaySettings
    session: AsyncSession
    vault: Vault
    secrets: list[str] = field(default_factory=list)  # filled as credentials are injected

    async def credential(self, kind: str, name: str) -> str:
        from reinly_gateway.vault import VaultError

        try:
            value = await self.vault.get(self.tenant_id, kind, name)
        except VaultError as error:
            raise Unavailable(str(error)) from error
        self.secrets.append(value)
        return value


@dataclass
class Outcome:
    status: Status
    started_at: datetime
    finished_at: datetime
    result: dict[str, Any] = field(default_factory=dict)
    exit_code: int | None = None
    http_status: int | None = None
    rows_affected: int | None = None
    error_code: str | None = None

    @property
    def duration_ms(self) -> int:
        return max(0, int((self.finished_at - self.started_at).total_seconds() * 1000))

    def scrubbed(self, secrets: list[str]) -> Outcome:
        if not secrets:
            return self
        self.result = _scrub_value(self.result, secrets)
        return self

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "duration_ms": self.duration_ms,
            "exit_code": self.exit_code,
            "http_status": self.http_status,
            "rows_affected": self.rows_affected,
            "result": self.result,
            "error_code": self.error_code,
        }


def scrub(text: str, secrets: list[str]) -> str:
    from reinly_gateway.vault import scrub as vault_scrub

    return vault_scrub(text, secrets)


def _scrub_value(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, str):
        return scrub(value, secrets)
    if isinstance(value, list):
        return [_scrub_value(v, secrets) for v in value]
    if isinstance(value, dict):
        return {k: _scrub_value(v, secrets) for k, v in value.items()}
    return value


def now() -> datetime:
    return datetime.now(UTC)


def cut(data: bytes, limit: int) -> tuple[str, bool]:
    """Decode output, capped at ``limit`` bytes. Returns (text, truncated)."""
    truncated = len(data) > limit
    return data[:limit].decode("utf-8", errors="replace"), truncated


class Executor(Protocol):
    types: frozenset[str]

    async def execute(self, context: ExecutionContext) -> Outcome: ...
