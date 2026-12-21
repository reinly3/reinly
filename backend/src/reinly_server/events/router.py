"""Live event streams over SSE (09-live-events.md).

Agent control stream (11.9): SSE push of kill-switch events.

``GET /v1/agents/me/control-stream`` streams the calling agent's control events
(``agent.status_changed``, ``killswitch.changed``, ``approval.decided``,
``action.completed``) from the Redis stream ``agent:{id}:control``, which the outbox relay
fills within ``REINLY_OUTBOX_RELAY_INTERVAL_MS``. Clients resume with ``Last-Event-ID``;
delivery is at least once (deduplicate by ``id``). A keepalive comment is sent while idle,
and the connection ends after ``REINLY_CONTROL_STREAM_MAX_S`` so clients reconnect with a
fresh token. The SDK also polls ``GET /v1/agents/me`` as a fallback, and the API and the
gateway enforce the kill switch on every request regardless of the push.

A suspended agent may still connect (it is told it was stopped); it can't do anything else.

Tenant feed (13.1.6): ``GET /v1/events/stream`` streams the tenant's feed
``tenant:{id}:feed`` to dashboard users of any role, optionally filtered by event type
(``types=action.*,approval.requested``) and agent. Events carry IDs and outcomes only, never
action parameters (09 §5), so every role may read the feed. When ``Last-Event-ID`` points at
an entry that has already been trimmed, the first event is ``resync.required`` and the stream
continues from the newest entry; the client reloads its views over REST. The admin is
authorised when the stream opens, and the stream ends after ``REINLY_CONTROL_STREAM_MAX_S``
(at most the access token lifetime by default), so the client reconnects with a current token.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse

from reinly_server.agents.schemas import AGENT_ID_PATTERN
from reinly_server.auth.deps import ProposingAgent, require_roles
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.container import Container
from reinly_server.core.deps import ContainerDep
from reinly_server.core.errors import GovernanceUnavailableError, ValidationFailedError
from reinly_server.events.service import control_stream, feed_stream

router = APIRouter(tags=["events"])
STREAM_ID = re.compile(r"^\d{1,20}-\d{1,20}$")
TYPE_FILTER = re.compile(r"^[a-z_]{1,40}(\.(\*|[a-z_]{1,40}))?$")
MAX_TYPE_FILTERS = 20
AnyAdmin = Annotated[AdminPrincipal, require_roles("superadmin", "approver", "auditor")]
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def stream_client(container: Container) -> tuple[Any, int | None]:
    """The Redis client for blocking reads, and the longest block it allows (None = any).

    The container's ``stream_redis`` has a read timeout that covers ``control_stream_block_ms``.
    Without it (tests that build a container by hand), reads go through the main client, whose
    socket timeout is short; Redis checks blocking timeouts about every 100 ms, so each read
    blocks for at most the socket timeout minus that.
    """
    if container.stream_redis is not None:
        return container.stream_redis, None
    if container.redis is None:
        raise GovernanceUnavailableError("redis not configured")
    return container.redis, max(10, container.settings.redis_timeout_ms - 120)


async def read_entries(
    request: Request,
    redis: Any,
    stream: str,
    cursor: str,
    *,
    deadline: float,
    block_ms: int,
    poll_ms: int,
) -> AsyncIterator[tuple[str, str] | None]:
    """Yield ``(entry_id, raw_event)`` from ``stream`` after ``cursor``; ``None`` = keep-alive."""
    idle_since = time.monotonic()
    while time.monotonic() < deadline:
        if await request.is_disconnected():
            return
        batch: Any = await redis.xread({stream: cursor}, count=100, block=poll_ms)
        if not batch:
            if (time.monotonic() - idle_since) * 1000 >= block_ms:
                idle_since = time.monotonic()
                yield None
            continue
        idle_since = time.monotonic()
        for _, entries in batch:
            for entry_id, fields in entries:
                cursor = str(entry_id)
                raw = fields.get("event")
                if raw:
                    yield cursor, str(raw)


def sse(entry_id: str, raw: str) -> str:
    event = json.loads(raw)
    envelope = {"id": entry_id, **event}
    data = json.dumps(envelope, separators=(",", ":"))
    return f"id: {entry_id}\nevent: {event.get('type', 'message')}\ndata: {data}\n\n"


@router.get(
    "/v1/agents/me/control-stream",
    operation_id="streamAgentControlEvents",
    summary="SSE stream of control events for the calling agent (kill switch, own approvals)",
    response_class=StreamingResponse,
)
async def control_events(
    request: Request,
    caller: ProposingAgent,
    container: ContainerDep,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID", max_length=50),
) -> StreamingResponse:
    redis, poll_cap = stream_client(container)
    stream = control_stream(caller[1].id)
    start = last_event_id if last_event_id and STREAM_ID.match(last_event_id) else "$"
    settings = container.settings
    block_ms = settings.control_stream_block_ms
    poll_ms = block_ms if poll_cap is None else min(block_ms, poll_cap)
    deadline = time.monotonic() + settings.control_stream_max_s

    async def events() -> AsyncIterator[str]:
        cursor: str = start
        if cursor == "$":  # resolve "$" once, so nothing published meanwhile is skipped
            latest: Any = await redis.xrevrange(stream, count=1)
            cursor = str(latest[0][0]) if latest else "0-0"
        yield "retry: 2000\n\n"
        async for item in read_entries(
            request, redis, stream, cursor, deadline=deadline, block_ms=block_ms, poll_ms=poll_ms
        ):
            yield ": keepalive\n\n" if item is None else sse(*item)

    return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)


# ------------------------------------------------------------------ tenant feed (13.1.6)


def parse_type_filter(raw: str | None) -> tuple[frozenset[str], tuple[str, ...]] | None:
    """``action.*,approval.requested`` -> (exact types, prefixes); None means every type."""
    if raw is None or not raw.strip():
        return None
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if len(parts) > MAX_TYPE_FILTERS:
        raise ValidationFailedError(f"at most {MAX_TYPE_FILTERS} event type filters")
    exact: set[str] = set()
    prefixes: list[str] = []
    for part in parts:
        if not TYPE_FILTER.match(part):
            raise ValidationFailedError(f"invalid event type filter: {part!r}")
        if part.endswith(".*"):
            prefixes.append(part[:-1])  # keep the dot: "action." matches "action.decided"
        elif "." not in part:
            prefixes.append(part + ".")
        else:
            exact.add(part)
    return frozenset(exact), tuple(prefixes)


def wanted(
    event: dict[str, Any],
    types: tuple[frozenset[str], tuple[str, ...]] | None,
    agent_id: str | None,
) -> bool:
    """Whether one feed event passes the client's filters."""
    event_type = str(event.get("type", ""))
    if types is not None:
        exact, prefixes = types
        if event_type not in exact and not event_type.startswith(prefixes):
            return False
    if agent_id is not None:
        data = event.get("data")
        if not isinstance(data, dict) or data.get("agent_id") != agent_id:
            return False
    return True


def stream_id(value: str) -> tuple[int, int]:
    millis, seq = value.split("-", 1)
    return int(millis), int(seq)


def resync_event(entry_id: str, tenant_id: str, reason: str) -> str:
    envelope = {
        "id": entry_id,
        "type": "resync.required",
        "occurred_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
        "tenant_id": tenant_id,
        "data": {"reason": reason},
    }
    data = json.dumps(envelope, separators=(",", ":"))
    return f"id: {entry_id}\nevent: resync.required\ndata: {data}\n\n"


@router.get(
    "/v1/events/stream",
    operation_id="streamTenantEvents",
    summary="SSE stream of tenant events for the dashboard (09-live-events.md)",
    response_class=StreamingResponse,
)
async def tenant_events(
    request: Request,
    admin: AnyAdmin,
    container: ContainerDep,
    types: Annotated[str | None, Query(max_length=1000)] = None,
    agent_id: Annotated[str | None, Query(pattern=AGENT_ID_PATTERN)] = None,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID", max_length=50),
) -> StreamingResponse:
    redis, poll_cap = stream_client(container)
    type_filter = parse_type_filter(types)
    stream = feed_stream(admin.tenant_id)
    resume = last_event_id if last_event_id and STREAM_ID.match(last_event_id) else None
    settings = container.settings
    block_ms = settings.control_stream_block_ms
    poll_ms = block_ms if poll_cap is None else min(block_ms, poll_cap)
    deadline = time.monotonic() + settings.control_stream_max_s

    async def events() -> AsyncIterator[str]:
        yield "retry: 3000\n\n"
        cursor = resume
        if cursor is not None and cursor != "0-0":
            oldest: Any = await redis.xrange(stream, count=1)
            if oldest and stream_id(cursor) < stream_id(str(oldest[0][0])):
                cursor = None  # trimmed: tell the client to reload, then go live
                latest: Any = await redis.xrevrange(stream, count=1)
                newest = str(latest[0][0]) if latest else "0-0"
                yield resync_event(newest, admin.tenant_id, "last_event_id_too_old")
                cursor = newest
        if cursor is None:  # resolve "$" once, so nothing published meanwhile is skipped
            latest = await redis.xrevrange(stream, count=1)
            cursor = str(latest[0][0]) if latest else "0-0"
        async for item in read_entries(
            request, redis, stream, cursor, deadline=deadline, block_ms=block_ms, poll_ms=poll_ms
        ):
            if item is None:
                yield ": keep-alive\n\n"
            elif wanted(json.loads(item[1]), type_filter, agent_id):
                yield sse(*item)

    return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)
