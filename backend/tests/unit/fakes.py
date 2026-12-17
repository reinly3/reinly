"""Fakes for unit tests: readiness checks and a minimal in-memory Redis."""

from __future__ import annotations

from types import TracebackType
from typing import Any


async def ok_check() -> None:
    return None


class FakePipeline:
    def __init__(self, redis: FakeRedis) -> None:
        self.redis = redis
        self.ops: list[tuple[str, tuple[Any, ...]]] = []

    async def __aenter__(self) -> FakePipeline:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    def incr(self, key: str) -> FakePipeline:
        self.ops.append(("incr", (key,)))
        return self

    def expire(self, key: str, seconds: int) -> FakePipeline:
        self.ops.append(("expire", (key, seconds)))
        return self

    async def execute(self) -> list[Any]:
        if self.redis.fail:
            raise ConnectionError("fake redis is down")
        results: list[Any] = []
        for op, args in self.ops:
            if op == "incr":
                self.redis.data[args[0]] = int(self.redis.data.get(args[0], 0)) + 1
                results.append(self.redis.data[args[0]])
            else:
                self.redis.expiries[args[0]] = args[1]
                results.append(True)
        return results


class FakeRedis:
    """Just enough of redis.asyncio.Redis for the rate limiter and readiness."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.expiries: dict[str, int] = {}
        self.fail = False

    def pipeline(self, transaction: bool = True) -> FakePipeline:
        return FakePipeline(self)

    async def ping(self) -> bool:
        if self.fail:
            raise ConnectionError("fake redis is down")
        return True

    async def aclose(self) -> None:
        return None
