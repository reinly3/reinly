"""Privacy operations (task 18.7, docs/operations/privacy.md).

    python -m reinly_server.privacy.cli purge [--apply]
    python -m reinly_server.privacy.cli erase-user --tenant default --user usr_... --reason "..."
    python -m reinly_server.privacy.cli export-user --tenant default --user usr_...

``purge`` counts (or, with ``--apply``, removes) parameters, context and results of finished
actions older than ``REINLY_ACTION_DATA_RETENTION_DAYS``, and expired sessions older than
``REINLY_SESSION_RETENTION_DAYS``. The API's background worker does the same every hour;
the command is for a first run or an audit. ``erase-user`` cannot be undone.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from reinly_server.actions.models import Action
from reinly_server.core.config import Settings, load_settings
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.privacy.service import (
    PrivacyError,
    erase_user,
    export_user,
    purge_action_data,
    purge_old_sessions,
)
from reinly_server.tenancy.repository import TenantRepository


async def _purge(settings: Settings, apply: bool) -> int:
    days = settings.action_data_retention_days
    engine = create_engine(settings)
    try:
        factory = create_session_factory(engine)
        if not apply:
            async with factory() as session:
                waiting = 0
                if days is not None:
                    cutoff = datetime.now(UTC) - timedelta(days=days)
                    waiting = int(
                        await session.scalar(
                            select(func.count())
                            .select_from(Action)
                            .where(
                                Action.completed_at < cutoff,
                                Action.parameters_purged_at.is_(None),
                            )
                        )
                        or 0
                    )
            print(
                json.dumps({"retention_days": days, "actions_to_purge": waiting, "applied": False})
            )
            return 0
        total = sessions = 0
        if days is not None:
            while True:
                async with factory() as session, session.begin():
                    result = await purge_action_data(
                        session, days, batch=settings.privacy_purge_batch
                    )
                total += result.actions
                if result.actions < settings.privacy_purge_batch:
                    break
        async with factory() as session, session.begin():
            sessions = await purge_old_sessions(session, settings.session_retention_days)
        print(json.dumps({"retention_days": days, "actions_purged": total,
                          "sessions_deleted": sessions, "applied": True}))  # fmt: skip
        return 0
    finally:
        await engine.dispose()


async def _user(settings: Settings, tenant_name: str, user_id: str, reason: str | None) -> int:
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            tenant = await TenantRepository(session).get_by_name(tenant_name)
            if tenant is None:
                print(f"tenant {tenant_name!r} not found", file=sys.stderr)
                return 2
            try:
                if reason is None:
                    data = await export_user(session, tenant.id, user_id)
                    print(json.dumps(data, indent=2, default=str))
                else:
                    user = await erase_user(
                        session, tenant.id, user_id, actor="privacy-cli", reason=reason
                    )
                    print(json.dumps({"user_id": user.id, "erased_at": str(user.erased_at)}))
            except PrivacyError as error:
                print(f"refused: {error}", file=sys.stderr)
                return 1
        return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m reinly_server.privacy.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    purge = commands.add_parser("purge", help="apply the action-data and session retention")
    purge.add_argument("--apply", action="store_true", help="really remove (default: count)")
    for name, help_text in (("erase-user", "erase a dashboard user's personal data"),
                            ("export-user", "print what Reinly holds about a user")):  # fmt: skip
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("--tenant", default="default")
        sub.add_argument("--user", required=True)
        if name == "erase-user":
            sub.add_argument("--reason", required=True)
    args = parser.parse_args(argv)
    settings = load_settings()
    if args.command == "purge":
        return asyncio.run(_purge(settings, args.apply))
    reason = getattr(args, "reason", None)
    return asyncio.run(_user(settings, args.tenant, args.user, reason))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
