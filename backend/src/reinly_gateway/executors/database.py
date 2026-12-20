"""Database executor (10.2.5, 10.2.6): PostgreSQL with read-only and write modes.

* The connection string comes from the vault (``database`` / the target's connection name).
* ``db_query`` runs in a **read-only transaction**: PostgreSQL itself refuses any write,
  whatever the SQL says. ``db_write`` runs in a normal transaction that is committed.
* One statement only (a prepared statement), with bind parameters.
* ``statement_timeout`` is set from the action (capped by the gateway), and rows are read
  through a cursor up to ``max_rows`` (+1 to report truncation).
"""

from __future__ import annotations

import datetime as dt
import decimal
import uuid
from typing import Any

from reinly_gateway.executors.base import ExecutionContext, Outcome, Unavailable, now

MAX_ROWS = 100_000


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (dt.date, dt.datetime, dt.time)):
        return value.isoformat()
    if isinstance(value, (decimal.Decimal, uuid.UUID)):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "\\x" + bytes(value).hex()
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    return str(value)


class DatabaseExecutor:
    types = frozenset({"db_query", "db_write"})

    async def execute(self, context: ExecutionContext) -> Outcome:
        import asyncpg

        name = str(context.target.get("connection", ""))
        dsn = await context.credential("database", name)
        params = context.parameters
        timeout = min(int(params.get("timeout_seconds", 30)), context.settings.max_execution_s)
        max_rows = min(int(params.get("max_rows", 1000)), MAX_ROWS)
        args = list(params.get("params") or [])
        started = now()
        try:
            connection = await asyncpg.connect(dsn, timeout=10, command_timeout=timeout + 5)
        except (OSError, asyncpg.PostgresError) as error:
            raise Unavailable(f"database {name!r} can't be reached") from error
        try:
            readonly = context.type == "db_query"
            async with connection.transaction(readonly=readonly):
                await connection.execute(f"SET LOCAL statement_timeout = {timeout * 1000}")
                statement = await connection.prepare(str(params["sql"]))
                if statement.get_attributes():
                    rows: list[dict[str, Any]] = []
                    truncated = False
                    async for record in statement.cursor(*args, prefetch=min(max_rows + 1, 1000)):
                        if len(rows) >= max_rows:
                            truncated = True
                            break
                        rows.append({k: _jsonable(v) for k, v in record.items()})
                    result: dict[str, Any] = {"rows": rows, "truncated": truncated}
                    affected = len(rows)
                else:
                    await statement.fetch(*args)
                    tag = statement.get_statusmsg() or ""
                    words = tag.split()
                    affected = int(words[-1]) if words and words[-1].isdigit() else 0
                    result = {"status": tag}
        except asyncpg.QueryCanceledError:
            return Outcome("timeout", started, now(), {"error": f"timed out after {timeout}s"},
                           error_code="EXECUTION_TIMEOUT")  # fmt: skip
        except asyncpg.PostgresError as error:
            return Outcome("failed", started, now(),
                           {"error": type(error).__name__, "sqlstate": error.sqlstate},
                           error_code="EXECUTION_FAILED")  # fmt: skip
        finally:
            await connection.close()
        return Outcome("succeeded", started, now(), result, rows_affected=affected)
