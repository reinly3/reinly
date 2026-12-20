"""Write live events to the outbox, in the caller's transaction."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reinly_server.core.repository import Service
from reinly_server.events.models import OutboxEvent

logger = logging.getLogger("reinly.events")

FEED_MAXLEN = 100_000  # 09-live-events.md §2
CONTROL_MAXLEN = 1_000
# Event types an agent also receives on its own control stream (09 §2).
CONTROL_TYPES = frozenset(
    {"agent.status_changed", "killswitch.changed", "approval.decided", "action.completed"}
)


def feed_stream(tenant_id: str) -> str:
    return f"tenant:{tenant_id}:feed"


def control_stream(agent_id: str) -> str:
    return f"agent:{agent_id}:control"


def _timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class EventService(Service):
    async def emit(
        self,
        *,
        tenant_id: str,
        event_type: str,
        data: dict[str, Any],
        agent_id: str | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        """Queue one event for the tenant feed (and the agent's control stream if relevant)."""
        payload = {
            "type": event_type,
            "occurred_at": _timestamp(occurred_at or datetime.now(UTC)),
            "tenant_id": tenant_id,
            "data": data,
        }
        streams = [feed_stream(tenant_id)]
        if agent_id is not None and event_type in CONTROL_TYPES:
            streams.append(control_stream(agent_id))
        await self.session.execute(
            insert(OutboxEvent),
            [
                {"tenant_id": tenant_id, "stream": s, "event_type": event_type, "payload": payload}
                for s in streams
            ],
        )

    async def emit_control_only(
        self, *, tenant_id: str, event_type: str, agent_id: str, data: dict[str, Any]
    ) -> None:
        """Queue an event for one agent's control stream only (e.g. a global stop)."""
        payload = {
            "type": event_type,
            "occurred_at": _timestamp(datetime.now(UTC)),
            "tenant_id": tenant_id,
            "data": data,
        }
        await self.session.execute(
            insert(OutboxEvent),
            [{"tenant_id": tenant_id, "stream": control_stream(agent_id),
              "event_type": event_type, "payload": payload}],
        )  # fmt: skip


def _maxlen(stream: str) -> int:
    return CONTROL_MAXLEN if stream.startswith("agent:") else FEED_MAXLEN


async def publish_pending(
    session_factory: async_sessionmaker[AsyncSession], redis: Redis, batch: int = 200
) -> int:
    """Publish up to ``batch`` committed events to Redis Streams. Returns how many.

    ``FOR UPDATE SKIP LOCKED`` lets several API replicas run the relay at once. If Redis
    fails, the transaction rolls back and the events are published on a later run (at least
    once; consumers deduplicate by stream entry ID).
    """
    async with session_factory() as session, session.begin():
        rows: Iterable[OutboxEvent] = (
            await session.scalars(
                select(OutboxEvent)
                .where(OutboxEvent.published_at.is_(None))
                .order_by(OutboxEvent.id)
                .limit(batch)
                .with_for_update(skip_locked=True)
            )
        ).all()
        published: list[int] = []
        for row in rows:
            await redis.xadd(
                row.stream,
                {"event": json.dumps(row.payload, separators=(",", ":"))},
                maxlen=_maxlen(row.stream),
                approximate=True,
            )
            published.append(row.id)
        if published:
            await session.execute(
                update(OutboxEvent)
                .where(OutboxEvent.id.in_(published))
                .values(published_at=datetime.now(UTC))
            )
        return len(published)
