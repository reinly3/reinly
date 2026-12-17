"""Basic rate limiting (task 3.2.10).

Fixed one-minute windows per client, counted in Redis (shared by all API replicas):
``INCR rl:<client>:<window>`` plus an expiry. Over the limit → ``429 RATE_LIMITED`` with
``Retry-After``.

Client identity for now: a hash of the ``Authorization`` header if present (so each API
key/token gets its own budget), otherwise the client IP. Phase 4 switches this to the
authenticated agent ID and adds per-tenant limits.

**Fail closed** (04-failure-modes §1): if Redis can't be reached, requests are refused
with ``503 GOVERNANCE_UNAVAILABLE``. ``REINLY_RATE_LIMIT_ON_REDIS_ERROR=allow`` exists for
local development only; the settings refuse it elsewhere.

Health, metrics and local API-docs endpoints are not limited.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass

from redis.asyncio import Redis
from starlette.types import ASGIApp, Receive, Scope, Send

from reinly_server.core.errors import PROBLEM_MEDIA_TYPE, ErrorCode, problem_body

logger = logging.getLogger("reinly.rate_limit")

EXEMPT_PATHS = frozenset(
    {"/healthz", "/readyz", "/metrics", "/docs", "/docs/oauth2-redirect", "/openapi.json"}
)
WINDOW_SECONDS = 60


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    retry_after_s: int


class RateLimiter:
    def __init__(
        self, redis: Redis, limit: int, window_s: int = WINDOW_SECONDS, prefix: str = "rl"
    ) -> None:
        self.redis = redis
        self.limit = limit
        self.window_s = window_s
        self.prefix = prefix

    async def hit(self, client_key: str, now: float | None = None) -> RateLimitResult:
        now = time.time() if now is None else now
        window = int(now // self.window_s)
        key = f"{self.prefix}:{client_key}:{window}"
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, self.window_s * 2)
            count, _ = await pipe.execute()
        count = int(count)
        retry_after = max(1, int((window + 1) * self.window_s - now))
        return RateLimitResult(
            allowed=count <= self.limit,
            limit=self.limit,
            remaining=max(0, self.limit - count),
            retry_after_s=retry_after,
        )


def client_key(scope: Scope) -> str:
    for name, value in scope.get("headers", []):
        if name.lower() == b"authorization":
            return "auth:" + hashlib.sha256(value).hexdigest()[:32]
    client = scope.get("client")
    host = client[0] if client else "unknown"
    return f"ip:{host}"


class RateLimitMiddleware:
    """Pure ASGI middleware; placed inside RequestContextMiddleware so 429s carry the request ID."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in EXEMPT_PATHS:
            await self.app(scope, receive, send)
            return

        state = scope["app"].state
        container = getattr(state, "container", None)
        settings = getattr(container, "settings", None)
        if settings is not None and not settings.rate_limit_enabled:
            await self.app(scope, receive, send)
            return
        metrics = getattr(state, "metrics", None)

        redis = getattr(container, "redis", None)
        if settings is None or redis is None:
            await self._reply(
                send, scope, ErrorCode.GOVERNANCE_UNAVAILABLE, "rate limiter unavailable"
            )
            return

        try:
            result = await RateLimiter(redis, settings.rate_limit_per_minute).hit(client_key(scope))
        except Exception:
            logger.warning("rate limiter backend unavailable", exc_info=True)
            if metrics is not None:
                metrics.rate_limit_errors.inc()
            if settings.rate_limit_on_redis_error == "allow" and settings.is_local:
                await self.app(scope, receive, send)
                return
            await self._reply(
                send, scope, ErrorCode.GOVERNANCE_UNAVAILABLE, "rate limiter unavailable"
            )
            return

        if not result.allowed:
            if metrics is not None:
                metrics.rate_limited.inc()
            await self._reply(
                send,
                scope,
                ErrorCode.RATE_LIMITED,
                f"limit of {result.limit} requests per minute exceeded",
                extra_headers=[
                    (b"retry-after", str(result.retry_after_s).encode()),
                    (b"ratelimit-limit", str(result.limit).encode()),
                    (b"ratelimit-remaining", b"0"),
                ],
            )
            return
        await self.app(scope, receive, send)

    @staticmethod
    async def _reply(
        send: Send,
        scope: Scope,
        code: ErrorCode,
        detail: str,
        extra_headers: list[tuple[bytes, bytes]] | None = None,
    ) -> None:
        body = json.dumps(problem_body(code, detail=detail, instance=scope.get("path"))).encode()
        headers = [
            (b"content-type", PROBLEM_MEDIA_TYPE.encode()),
            (b"content-length", str(len(body)).encode()),
            *(extra_headers or []),
        ]
        await send(
            {
                "type": "http.response.start",
                "status": problem_body(code)["status"],
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": body})
