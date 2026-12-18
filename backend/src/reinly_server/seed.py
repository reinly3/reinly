"""Seed data for local development and staging (tasks 3.2.7, 4.2.12).

    python -m reinly_server.seed            # uses REINLY_* settings
    make seed

Idempotent: running it again changes nothing. It refuses to run in ``production``.

Creates:

* the default tenant;
* the bootstrap admin (role ``superadmin``): e-mail ``REINLY_BOOTSTRAP_ADMIN_EMAIL``
  (default ``admin@reinly.local``), password ``REINLY_BOOTSTRAP_ADMIN_PASSWORD``. If no
  password is set, a random one is generated and printed **once**; store it in the team
  password manager. Lost it? ``python -m reinly_server.auth.cli reset-password``.

* the default policy pack (roles read-only, developer, ops, restricted and the baseline
  policies), on a tenant that has none yet.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Callable

from reinly_server.auth.users import UserService, generate_password, normalise_email
from reinly_server.core.config import Settings, load_settings
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.policies.service import PolicyService
from reinly_server.tenancy.models import Tenant
from reinly_server.tenancy.service import TenantService

logger = logging.getLogger("reinly.seed")

DEFAULT_TENANT_NAME = "default"
DEFAULT_ADMIN_EMAIL = "admin@reinly.local"


async def seed(
    settings: Settings, *, on_generated_password: Callable[[str, str], None] | None = None
) -> dict[str, str]:
    """Create the seed data if missing and return the IDs of what exists afterwards.

    A generated admin password is never returned or logged: it is passed once to
    ``on_generated_password(email, password)`` (the CLI prints it).
    """
    if settings.env == "production":
        raise RuntimeError("refusing to seed a production environment")
    engine = create_engine(settings)
    result: dict[str, str] = {}
    try:
        async with create_session_factory(engine)() as session, session.begin():
            service = TenantService(session)
            tenant: Tenant | None = await service.tenants.get_by_name(DEFAULT_TENANT_NAME)
            if tenant is None:
                tenant = await service.create(DEFAULT_TENANT_NAME)
                logger.info("created default tenant", extra={"tenant_id": tenant.id})
            result["tenant_id"] = tenant.id
            # Tenants created before Phase 6 get the default policy pack now.
            if await PolicyService(session).install_default_pack(tenant.id):
                logger.info("installed the default policy pack", extra={"tenant_id": tenant.id})

            users = UserService(session)
            email = normalise_email(settings.bootstrap_admin_email or DEFAULT_ADMIN_EMAIL)
            admin = await users.users.get_by_email_in_tenant(tenant.id, email)
            if admin is None:
                configured = settings.bootstrap_admin_password
                password = configured.get_secret_value() if configured else generate_password()
                admin = await users.create(
                    tenant_id=tenant.id,
                    email=email,
                    display_name="Bootstrap admin",
                    role="superadmin",
                    password=password,
                )
                logger.info("created bootstrap admin", extra={"user_id": admin.id})
                if configured is None and on_generated_password is not None:
                    on_generated_password(email, password)
            result["admin_user_id"] = admin.id
            result["admin_email"] = email
            return result
    finally:
        await engine.dispose()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    generated: list[str] = []

    def remember(email: str, password: str) -> None:
        generated.append(f"Generated password for {email} (shown once, store it now): {password}")

    result = asyncio.run(seed(load_settings(), on_generated_password=remember))
    for key, value in result.items():
        print(f"{key}={value}")
    for line in generated:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
