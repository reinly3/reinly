"""Agent control stream (11.9, 09-live-events.md): SSE push of kill-switch events.

``GET /v1/agents/me/control-stream`` streams the calling agent's control events
(``agent.status_changed``, ``killswitch.changed``, ``approval.decided``,
``action.completed``) from the Redis stream ``agent:{id}:control``, which the outbox relay
fills within ``REINLY_OUTBOX_RELAY_INTERVAL_MS``. Clients resume with ``Last-Event-ID``;
delivery is at least once (deduplicate by ``id``). A keepalive comment is sent while idle,
and the connection ends after ``REINLY_CONTROL_STREAM_MAX_S`` so clients reconnect with a
fresh token. The SDK also polls ``GET /v1/agents/me`` as a fallback, and the API and the
gateway enforce the kill switch on every request regardless of the push.

A suspended agent may still connect (it is told it was stopped); it can't do anything else.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Header, Request
from fastapi.responses import StreamingResponse

from reinly_server.auth.deps import ProposingAgent
from reinly_server.core.deps import ContainerDep
from reinly_server.core.errors import GovernanceUnavailableError
from reinly_server.events.service import control_stream

router = APIRouter(tags=["events"])
STREAM_ID = re.compile(r"^\d{1,20}-\d{1,20}$")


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
    redis = container.redis
    if redis is None:
        raise GovernanceUnavailableError("redis not configured")
    stream = control_stream(caller[1].id)
    start = last_event_id if last_event_id and STREAM_ID.match(last_event_id) else "$"
    settings = container.settings
    block_ms = settings.control_stream_block_ms
    deadline = time.monotonic() + settings.control_stream_max_s

    async def events() -> AsyncIterator[str]:
        cursor: str = start
        if cursor == "$":  # resolve "$" once, so nothing published meanwhile is skipped
            latest: Any = await redis.xrevrange(stream, count=1)
            cursor = str(latest[0][0]) if latest else "0-0"
        yield "retry: 2000\n\n"
        while time.monotonic() < deadline:
            if await request.is_disconnected():
                return
            batch: Any = await redis.xread({stream: cursor}, count=100, block=block_ms)
            if not batch:
                yield ": keepalive\n\n"
                continue
            for _, entries in batch:
                for entry_id, fields in entries:
                    cursor = str(entry_id)
                    raw = fields.get("event")
                    if raw:
                        yield sse(cursor, str(raw))

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
