"""SIEM export of the audit log (17.10): JSON over HTTPS, and syslog (RFC 5424).

The audit log is the record of everything that happened (proposals, decisions, approvals,
kill switch, logins, configuration changes). Each configured destination has a cursor in
``export_cursors``; a worker sends entries after the cursor in id order and moves the cursor
only after the destination accepted them (at least once delivery: a destination may see an
entry twice after a failure, never miss one).

Only **sealed** entries are exported, with their chain index and hash, so a SIEM can check
them against Reinly's hash chain. The cursor never passes an unsealed entry, so nothing is
skipped while the sealer catches up.

* ``REINLY_SIEM_HTTP_URL``: ``POST`` of ``{"entries": [...]}`` batches, signed like the other
  webhooks (``X-Reinly-Event: audit.batch``, ``X-Reinly-Timestamp``, ``X-Reinly-Signature``),
  plus an optional ``Authorization`` header (``REINLY_SIEM_HTTP_AUTHORIZATION``, e.g. a
  Splunk HEC or Elastic API key).
* ``REINLY_SIEM_SYSLOG_ADDRESS`` (``host:port``) over ``REINLY_SIEM_SYSLOG_PROTOCOL``
  ``tls`` (required outside local/test), ``tcp`` (octet-counted framing, RFC 6587) or
  ``udp``: one RFC 5424 message per entry, the entry as JSON in the message body.

Exporting is observation, not enforcement: a failing destination is logged and retried and
never affects decisions.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import socket
import ssl
import time
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reinly_server.approvals.notify import TIMEOUT_S, sign
from reinly_server.audit.models import AuditLog
from reinly_server.core.config import Settings
from reinly_server.integrations.models import ExportCursor

logger = logging.getLogger("reinly.siem")
APP_NAME = "reinly"
FACILITY_AUTHPRIV = 10  # security/authorization messages


def entry_json(row: AuditLog) -> dict[str, Any]:
    return {
        "id": row.id,
        "occurred_at": row.occurred_at.isoformat(),
        "tenant_id": row.tenant_id,
        "event_type": row.event_type,
        "actor_type": row.actor_type,
        "actor_id": row.actor_id,
        "subject_type": row.subject_type,
        "subject_id": row.subject_id,
        "request_id": row.request_id,
        "data": row.data,
        "chain_index": row.chain_index,
        "hash": row.hash.hex() if row.hash else None,
    }


def severity(event_type: str) -> int:
    """Syslog severity: 4 warning for refusals, stops and failures; 5 notice otherwise."""
    noisy = ("failed", "refused", "blocked", "rejected", "killswitch", "suspended", "alert")
    return 4 if any(word in event_type for word in noisy) else 5


def syslog_message(entry: dict[str, Any], hostname: str) -> bytes:
    pri = FACILITY_AUTHPRIV * 8 + severity(str(entry["event_type"]))
    msgid = str(entry["event_type"]).replace(" ", "_")[:32] or "-"
    body = json.dumps(entry, separators=(",", ":"), default=str)
    header = f"<{pri}>1 {entry['occurred_at']} {hostname[:255]} {APP_NAME} - {msgid} -"
    return f"{header} {body}".encode()


async def _cursor(session: AsyncSession, name: str) -> ExportCursor:
    await session.execute(insert(ExportCursor).values(name=name).on_conflict_do_nothing())
    cursor = await session.scalar(
        select(ExportCursor).where(ExportCursor.name == name).with_for_update(skip_locked=True)
    )
    if cursor is None:
        raise RuntimeError("cursor locked by another exporter")
    return cursor


async def _next_batch(session: AsyncSession, after: int, limit: int) -> list[AuditLog]:
    """Sealed entries after ``after``, stopping before the first unsealed one."""
    first_unsealed = await session.scalar(
        select(func.min(AuditLog.id)).where(AuditLog.id > after, AuditLog.sealed_at.is_(None))
    )
    query = select(AuditLog).where(AuditLog.id > after).order_by(AuditLog.id).limit(limit)
    if first_unsealed is not None:
        query = query.where(AuditLog.id < first_unsealed)
    return list(await session.scalars(query))


async def send_http(
    settings: Settings, entries: list[dict[str, Any]], client: httpx.AsyncClient | None
) -> None:
    secret = settings.siem_http_secret
    if not settings.siem_http_url or secret is None:
        raise RuntimeError("SIEM HTTP is not configured")
    body = json.dumps({"entries": entries}, separators=(",", ":"), default=str).encode()
    timestamp = str(int(time.time()))
    headers = {
        "Content-Type": "application/json",
        "X-Reinly-Event": "audit.batch",
        "X-Reinly-Timestamp": timestamp,
        "X-Reinly-Signature": sign(secret.get_secret_value(), timestamp, body),
    }
    if settings.siem_http_authorization is not None:
        headers["Authorization"] = settings.siem_http_authorization.get_secret_value()
    own = client is None
    http = client or httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False)
    try:
        response = await http.post(settings.siem_http_url, content=body, headers=headers)
        response.raise_for_status()
    finally:
        if own:
            await http.aclose()


async def send_syslog(settings: Settings, entries: list[dict[str, Any]]) -> None:
    address = settings.siem_syslog_address or ""
    host, _, port_text = address.rpartition(":")
    if not host or not port_text.isdigit():
        raise RuntimeError("REINLY_SIEM_SYSLOG_ADDRESS must be host:port")
    port, hostname = int(port_text), socket.gethostname()
    messages = [syslog_message(e, hostname) for e in entries]
    protocol = settings.siem_syslog_protocol
    if protocol == "udp":
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol, remote_addr=(host.strip("[]"), port)
        )
        try:
            for message in messages:
                transport.sendto(message[:8192])
        finally:
            transport.close()
        return
    context = ssl.create_default_context() if protocol == "tls" else None
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(host.strip("[]"), port, ssl=context), timeout=TIMEOUT_S
    )
    try:
        for message in messages:  # octet counting (RFC 6587 / 5425)
            writer.write(str(len(message)).encode() + b" " + message)
        await asyncio.wait_for(writer.drain(), timeout=TIMEOUT_S)
    finally:
        writer.close()
        with contextlib.suppress(OSError, TimeoutError):
            await asyncio.wait_for(writer.wait_closed(), timeout=TIMEOUT_S)
    del reader


async def export_once(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    client: httpx.AsyncClient | None = None,
) -> dict[str, int]:
    """One pass for every configured destination. Returns how many entries each accepted."""
    destinations = []
    if settings.siem_http_url:
        destinations.append("siem-http")
    if settings.siem_syslog_address:
        destinations.append("siem-syslog")
    sent: dict[str, int] = {}
    for name in destinations:
        async with factory() as session:
            try:
                cursor = await _cursor(session, name)
            except RuntimeError:
                await session.rollback()
                continue  # another replica is exporting this destination
            rows = await _next_batch(session, cursor.last_id, settings.siem_batch_size)
            if not rows:
                await session.rollback()
                sent[name] = 0
                continue
            entries = [entry_json(r) for r in rows]
            try:
                if name == "siem-http":
                    await send_http(settings, entries, client)
                else:
                    await send_syslog(settings, entries)
            except (OSError, TimeoutError, httpx.HTTPError, ssl.SSLError, RuntimeError) as error:
                cursor.last_error = f"{type(error).__name__}: {error}"[:500]
                cursor.updated_at = datetime.now(UTC)
                await session.commit()
                logger.warning(
                    "SIEM export failed", extra={"destination": name, "error": type(error).__name__}
                )
                continue
            cursor.last_id = rows[-1].id
            cursor.exported += len(rows)
            cursor.last_error = None
            cursor.updated_at = datetime.now(UTC)
            await session.commit()
            sent[name] = len(rows)
    return sent
