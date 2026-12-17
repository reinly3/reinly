"""Seed data for local development and staging (task 3.2.7).

    python -m reinly_server.seed            # uses REINLY_* settings
    make seed

Idempotent: running it again changes nothing. It refuses to run in ``production``.
What it creates grows with each phase (agents, users and the default policy pack come
with Phases 4 and 6). For now it creates the default tenant.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from reinly_server.core.config import Settings, load_settings
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.tenancy.models import Tenant
from reinly_server.tenancy.service import TenantService

logger = logging.getLogger("reinly.seed")

DEFAULT_TENANT_NAME = "default"


async def seed(settings: Settings) -> dict[str, str]:
    """Create the seed data if missing. Returns the IDs of what exists afterwards."""
    if settings.env == "production":
        raise RuntimeError("refusing to seed a production environment")
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            service = TenantService(session)
            tenant: Tenant | None = await service.tenants.get_by_name(DEFAULT_TENANT_NAME)
            if tenant is None:
                tenant = await service.create(DEFAULT_TENANT_NAME)
                logger.info("created default tenant", extra={"tenant_id": tenant.id})
            return {"tenant_id": tenant.id}
    finally:
        await engine.dispose()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    result = asyncio.run(seed(load_settings()))
    for key, value in result.items():
        print(f"{key}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
