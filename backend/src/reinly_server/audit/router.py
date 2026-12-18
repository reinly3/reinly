"""Audit log endpoints (OpenAPI tag audit): query (5.2.7), export (5.2.8), verify (5.2.9)."""

from __future__ import annotations

import asyncio
import base64
import binascii
import csv
import io
import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Path, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from reinly_server.audit.chain import format_occurred_at
from reinly_server.audit.models import AuditLog
from reinly_server.audit.service import AuditService
from reinly_server.audit.verify import verify_tenant
from reinly_server.auth.deps import require_roles
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.container import Container
from reinly_server.core.deps import ContainerDep, SessionDep
from reinly_server.core.errors import (
    GovernanceUnavailableError,
    NotFoundError,
    ValidationFailedError,
)
from reinly_server.core.ids import new_ulid
from reinly_server.core.repository import MAX_PAGE_SIZE

logger = logging.getLogger("reinly.audit")
router = APIRouter(tags=["audit"])

AuditReader = Annotated[AdminPrincipal, require_roles("superadmin", "auditor")]
EXPORT_BATCH = 1000
MAX_EXPORT_DAYS = 366
JOB_TTL_S = 24 * 3600
_running_jobs: set[asyncio.Task[None]] = set()  # keep references so tasks aren't collected


class AuditEntryOut(BaseModel):
    chain_index: int | None
    occurred_at: datetime
    event_type: str
    actor_type: Literal["agent", "user", "system"]
    actor_id: str
    subject_type: str
    subject_id: str
    request_id: str | None
    data: dict[str, Any]
    hash: str | None
    sealed: bool

    @classmethod
    def of(cls, row: AuditLog) -> AuditEntryOut:
        return cls(
            chain_index=row.chain_index,
            occurred_at=row.occurred_at,
            event_type=row.event_type,
            actor_type=row.actor_type,
            actor_id=row.actor_id,
            subject_type=row.subject_type,
            subject_id=row.subject_id,
            request_id=row.request_id,
            data=row.data,
            hash=row.hash.hex() if row.hash else None,
            sealed=row.hash is not None,
        )


class AuditPage(BaseModel):
    items: list[AuditEntryOut]
    next_cursor: str | None


class VerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_index: int | None = Field(default=None, ge=1)


class AuditVerifyJob(BaseModel):
    job_id: str
    status: Literal["queued", "running", "passed", "failed"]
    started_at: datetime | None = None
    finished_at: datetime | None = None
    checked_entries: int = 0
    first_failure: dict[str, Any] | None = None
    checks: dict[str, bool] = Field(default_factory=dict)


def _encode_cursor(row_id: int) -> str:
    return base64.urlsafe_b64encode(str(row_id).encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> int:
    try:
        raw = base64.urlsafe_b64decode((cursor + "=" * (-len(cursor) % 4)).encode()).decode()
        return int(raw)
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise ValidationFailedError("invalid cursor") from exc


def _filters(
    tenant_id: str,
    event_type: str | None,
    actor_id: str | None,
    subject_id: str | None,
    start: datetime | None,
    end: datetime | None,
) -> list[Any]:
    conditions: list[Any] = [AuditLog.tenant_id == tenant_id]
    if event_type:
        if event_type.endswith(".*"):
            conditions.append(AuditLog.event_type.startswith(event_type[:-1]))
        else:
            conditions.append(AuditLog.event_type == event_type)
    if actor_id:
        conditions.append(AuditLog.actor_id == actor_id)
    if subject_id:
        conditions.append(AuditLog.subject_id == subject_id)
    if start:
        conditions.append(AuditLog.occurred_at >= start)
    if end:
        conditions.append(AuditLog.occurred_at < end)
    return conditions


@router.get("/v1/audit", operation_id="queryAuditLog", response_model=AuditPage)
async def query_audit_log(
    admin: AuditReader,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    event_type: Annotated[str | None, Query(max_length=100)] = None,
    actor_id: Annotated[str | None, Query(max_length=100)] = None,
    subject_id: Annotated[str | None, Query(max_length=100)] = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: Annotated[datetime | None, Query()] = None,
) -> AuditPage:
    """Newest first."""
    limit = max(1, min(limit, MAX_PAGE_SIZE))
    conditions = _filters(admin.tenant_id, event_type, actor_id, subject_id, from_, to)
    if cursor:
        conditions.append(AuditLog.id < _decode_cursor(cursor))
    rows = (
        await session.scalars(
            select(AuditLog).where(*conditions).order_by(AuditLog.id.desc()).limit(limit + 1)
        )
    ).all()
    page = rows[:limit]
    next_cursor = _encode_cursor(page[-1].id) if len(rows) > limit and page else None
    return AuditPage(items=[AuditEntryOut.of(r) for r in page], next_cursor=next_cursor)


CSV_COLUMNS = [
    "chain_index", "occurred_at", "event_type", "actor_type", "actor_id", "subject_type",
    "subject_id", "request_id", "hash", "data",
]  # fmt: skip


def _row_dict(row: AuditLog) -> dict[str, Any]:
    return {
        "chain_index": row.chain_index,
        "occurred_at": format_occurred_at(row.occurred_at),
        "event_type": row.event_type,
        "actor_type": row.actor_type,
        "actor_id": row.actor_id,
        "subject_type": row.subject_type,
        "subject_id": row.subject_id,
        "request_id": row.request_id,
        "hash": row.hash.hex() if row.hash else None,
        "data": row.data,
    }


def _csv_safe(value: str) -> str:
    """Stop spreadsheet formula injection (cells starting with = + - @)."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


@router.get(
    "/v1/audit/export",
    operation_id="exportAuditLog",
    summary="Streamed export (the export itself is audited)",
    response_class=StreamingResponse,
)
async def export_audit_log(
    admin: AuditReader,
    session: SessionDep,
    container: ContainerDep,
    format: Annotated[Literal["csv", "jsonl"], Query()],
    from_: Annotated[datetime, Query(alias="from")],
    to: Annotated[datetime, Query()],
) -> StreamingResponse:
    if to <= from_:
        raise ValidationFailedError("'to' must be after 'from'")
    if to - from_ > timedelta(days=MAX_EXPORT_DAYS):
        raise ValidationFailedError(f"export at most {MAX_EXPORT_DAYS} days at a time")
    await AuditService(session).record(
        tenant_id=admin.tenant_id,
        event_type="audit.exported",
        actor_type="user",
        actor_id=admin.user_id,
        subject_type="audit_log",
        subject_id=admin.tenant_id,
        data={"format": format, "from": from_.isoformat(), "to": to.isoformat()},
    )
    await session.commit()
    conditions = _filters(admin.tenant_id, None, None, None, from_, to)
    factory = container.session_factory
    assert factory is not None  # noqa: S101 - the session dependency already required it

    async def rows() -> AsyncIterator[str]:
        if format == "csv":
            yield ",".join(CSV_COLUMNS) + "\n"
        last_id = 0
        async with factory() as stream_session:
            while True:
                batch = (
                    await stream_session.scalars(
                        select(AuditLog)
                        .where(*conditions, AuditLog.id > last_id)
                        .order_by(AuditLog.id)
                        .limit(EXPORT_BATCH)
                    )
                ).all()
                if not batch:
                    return
                for row in batch:
                    item = _row_dict(row)
                    if format == "jsonl":
                        yield json.dumps(item, separators=(",", ":"), ensure_ascii=False) + "\n"
                    else:
                        buffer = io.StringIO()
                        writer = csv.writer(buffer)
                        writer.writerow(
                            [
                                _csv_safe(json.dumps(item[c], separators=(",", ":")))
                                if c == "data"
                                else _csv_safe("" if item[c] is None else str(item[c]))
                                for c in CSV_COLUMNS
                            ]
                        )
                        yield buffer.getvalue()
                last_id = batch[-1].id
                stream_session.expunge_all()

    media = "text/csv" if format == "csv" else "application/x-ndjson"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    filename = f"reinly-audit-{stamp}.{format}"
    return StreamingResponse(
        rows(),
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ------------------------------------------------------------------ verification jobs


def _job_key(tenant_id: str, job_id: str) -> str:
    return f"audit-verify:{tenant_id}:{job_id}"


async def _save_job(container: Container, tenant_id: str, job: AuditVerifyJob) -> None:
    if container.redis is None:
        raise GovernanceUnavailableError("redis not configured")
    await container.redis.set(_job_key(tenant_id, job.job_id), job.model_dump_json(), ex=JOB_TTL_S)


async def _run_job(
    container: Container, admin: AdminPrincipal, job: AuditVerifyJob, from_index: int
) -> None:
    job.status, job.started_at = "running", datetime.now(UTC)
    try:
        await _save_job(container, admin.tenant_id, job)
        assert container.session_factory is not None  # noqa: S101
        async with container.session_factory() as session, session.begin():
            result = await verify_tenant(
                session, admin.tenant_id, container.checkpoint_signer, from_index=from_index
            )
            job.status = "passed" if result.passed else "failed"
            job.checks, job.checked_entries = result.checks, result.checked_entries
            job.first_failure = result.first_failure
            await AuditService(session).record(
                tenant_id=admin.tenant_id,
                event_type="audit.verified",
                actor_type="user",
                actor_id=admin.user_id,
                subject_type="audit_log",
                subject_id=admin.tenant_id,
                data={
                    "job_id": job.job_id,
                    "passed": result.passed,
                    "checks": result.checks,
                    "checked_entries": result.checked_entries,
                    "first_failure": result.first_failure,
                },
            )
    except Exception as exc:  # a verification that can't finish is a failed verification
        logger.exception("audit verification job failed")
        job.status = "failed"
        job.first_failure = {"chain_index": None, "check": "job", "message": type(exc).__name__}
    job.finished_at = datetime.now(UTC)
    try:
        await _save_job(container, admin.tenant_id, job)
    except Exception:
        logger.exception("could not store audit verification result")


@router.post(
    "/v1/audit/verify",
    operation_id="verifyAuditLog",
    summary="Start a hash-chain verification job",
    status_code=202,
    response_model=AuditVerifyJob,
)
async def verify_audit_log(
    admin: AuditReader,
    container: ContainerDep,
    body: Annotated[VerifyRequest | None, Body()] = None,
) -> AuditVerifyJob:
    job = AuditVerifyJob(job_id=f"vrf_{new_ulid()}", status="queued")
    await _save_job(container, admin.tenant_id, job)
    task = asyncio.create_task(
        _run_job(container, admin, job.model_copy(), (body.from_index if body else None) or 1)
    )
    _running_jobs.add(task)
    task.add_done_callback(_running_jobs.discard)
    return job


@router.get(
    "/v1/audit/verify/{job_id}",
    operation_id="getAuditVerifyJob",
    response_model=AuditVerifyJob,
)
async def get_audit_verify_job(
    admin: AuditReader,
    container: ContainerDep,
    job_id: Annotated[str, Path(pattern=r"^vrf_[0-9A-HJKMNP-TV-Z]{26}$")],
) -> AuditVerifyJob:
    if container.redis is None:
        raise NotFoundError("job not found")
    raw = await container.redis.get(_job_key(admin.tenant_id, job_id))
    if raw is None:
        raise NotFoundError("job not found")
    return AuditVerifyJob.model_validate_json(raw)
