"""Tenant (organisation) administration (task 18.13, docs/architecture/25-multi-tenancy.md).

    python -m reinly_server.tenancy.cli create --name acme
    python -m reinly_server.tenancy.cli list

A new tenant starts with the default policy pack and nothing else. Add its first
SuperAdmin with ``python -m reinly_server.auth.cli create-user --tenant acme ...``.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import select

from reinly_server.core.config import Settings, load_settings
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.core.errors import ReinlyError
from reinly_server.tenancy.models import Tenant
from reinly_server.tenancy.service import TenantService


async def _create(settings: Settings, name: str) -> str:
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            tenant = await TenantService(session).create(name)
            return tenant.id
    finally:
        await engine.dispose()


async def _list(settings: Settings) -> list[tuple[str, str]]:
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session:
            rows = await session.execute(select(Tenant.id, Tenant.name).order_by(Tenant.name))
            return [(str(i), str(n)) for i, n in rows.all()]
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m reinly_server.tenancy.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="create a tenant with the default policy pack")
    create.add_argument("--name", required=True)
    commands.add_parser("list", help="list tenants")
    args = parser.parse_args(argv)
    settings = load_settings()
    if args.command == "list":
        for tenant_id, name in asyncio.run(_list(settings)):
            print(f"{tenant_id}  {name}")
        return 0
    try:
        tenant_id = asyncio.run(_create(settings, args.name))
    except ReinlyError as error:
        print(f"error: {error.detail or error.code.value}", file=sys.stderr)
        return 1
    print(f"tenant_id={tenant_id}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
