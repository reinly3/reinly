from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from reinly_server.core.config import load_settings
from reinly_server.core.container import Container
from reinly_server.core.rate_limit import RateLimiter
from reinly_server.seed import DEFAULT_TENANT_NAME, seed
from reinly_server.tenancy.models import Tenant


async def test_seed_is_idempotent(container: Container) -> None:
    settings = load_settings(env="test")
    first = await seed(settings)
    second = await seed(settings)
    assert first == second
    assert container.session_factory is not None
    async with container.session_factory() as session:
        count = await session.scalar(
            select(func.count()).select_from(Tenant).where(Tenant.name == DEFAULT_TENANT_NAME)
        )
    assert count == 1


async def test_seed_refuses_production() -> None:
    settings = load_settings(
        env="production",
        secret_key="k" * 48,
        database_url="postgresql://u:real-password@db:5432/reinly",
        tls_terminated_by_proxy=True,  # 18.6: production states how TLS is provided
        internal_tls="not_required",
    )
    with pytest.raises(RuntimeError, match="production"):
        await seed(settings)


async def test_rate_limiter_with_real_redis(container: Container) -> None:
    assert container.redis is not None
    limiter = RateLimiter(
        container.redis, limit=2, window_s=60, prefix=f"rl-test-{uuid.uuid4().hex}"
    )
    results = [await limiter.hit("client-a", now=1_800_000_000.0) for _ in range(3)]
    assert [r.allowed for r in results] == [True, True, False]
    assert results[-1].remaining == 0
    ttl = await container.redis.ttl(f"{limiter.prefix}:client-a:{1_800_000_000 // 60}")
    assert 0 < ttl <= 120
