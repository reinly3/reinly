"""Redis client (task 3.1.3): kill-switch fast path, caches, rate counters, event streams.

Redis is never the source of truth (01-system-architecture §6). Timeouts are short so a
slow Redis turns into a fast failure that callers handle by failing closed or falling
back to PostgreSQL (04-failure-modes §1).
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import cast

from redis.asyncio import Redis

from reinly_server.core.config import Settings


def create_redis(settings: Settings) -> Redis:
    """Create the client. It connects lazily on first command."""
    timeout = settings.redis_timeout_ms / 1000
    return Redis.from_url(
        settings.redis_url.get_secret_value(),
        socket_timeout=timeout,
        socket_connect_timeout=max(timeout, 1.0),
        health_check_interval=30,
        decode_responses=True,
    )


async def ping(client: Redis) -> bool:
    # redis-py types ping() as "Awaitable[bool] | bool" for its sync/async variants.
    return await cast(Awaitable[bool], client.ping())
