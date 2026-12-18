"""Admin CLI for dashboard users (task 4.2.12, bootstrap procedure).

    python -m reinly_server.auth.cli create-user --email ana@example.com --role approver \\
        --name "Ana"
    python -m reinly_server.auth.cli reset-password --email admin@reinly.local

A random password is generated and printed once. To choose it yourself, pipe it in with
``--password-stdin`` (it is never accepted as a command-line argument, so it doesn't end up
in the shell history or the process list). Uses the REINLY_* settings of the environment.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from reinly_server.auth.models import USER_ROLES
from reinly_server.auth.users import UserService, generate_password
from reinly_server.core.config import Settings, load_settings
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.core.errors import ReinlyError
from reinly_server.tenancy.repository import TenantRepository

DEFAULT_TENANT_NAME = "default"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m reinly_server.auth.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-user", help="create a dashboard user")
    create.add_argument("--email", required=True)
    create.add_argument("--role", required=True, choices=USER_ROLES)
    create.add_argument("--name", required=True, help="display name")
    reset = commands.add_parser("reset-password", help="set a new password and end sessions")
    reset.add_argument("--email", required=True)
    for sub in (create, reset):
        sub.add_argument("--tenant", default=DEFAULT_TENANT_NAME, help="tenant name")
        sub.add_argument(
            "--password-stdin", action="store_true", help="read the password from stdin"
        )
    return parser


async def run(args: argparse.Namespace, settings: Settings, password: str) -> str:
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            tenant = await TenantRepository(session).get_by_name(args.tenant)
            if tenant is None:
                raise SystemExit(f"tenant {args.tenant!r} not found; run the seed first")
            users = UserService(session)
            if args.command == "create-user":
                user = await users.create(
                    tenant_id=tenant.id,
                    email=args.email,
                    display_name=args.name,
                    role=args.role,
                    password=password,
                )
            else:
                user = await users.reset_password(
                    tenant_id=tenant.id, email=args.email, password=password
                )
            return user.id
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    generated = not args.password_stdin
    password = generate_password() if generated else sys.stdin.readline().rstrip("\n")
    try:
        user_id = asyncio.run(run(args, load_settings(), password))
    except ReinlyError as error:
        print(f"error: {error.detail or error.code.value}", file=sys.stderr)
        return 1
    print(f"user_id={user_id}")
    if generated:
        print(f"password={password}  (shown once; store it in the team password manager)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
