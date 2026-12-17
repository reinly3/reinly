"""Liveness and readiness (OpenAPI: /healthz, /readyz).

* ``/healthz``: the process is running. No dependencies are checked.
* ``/readyz``: the service can make safe decisions. Every readiness check (database,
  Redis, later the signing key and policy set) must pass within the timeout; otherwise
  503, so the load balancer stops sending traffic (fail closed, 04-failure-modes §1).
  Check failures are logged, but the response only says which check failed, not why.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from reinly_server import __version__
from reinly_server.core.container import ReadinessCheck
from reinly_server.core.deps import ContainerDep

logger = logging.getLogger("reinly.health")
router = APIRouter(tags=["health"])

CheckResult = Literal["ok", "failed"]


class Health(BaseModel):
    status: Literal["ok", "degraded", "unavailable"]
    checks: dict[str, CheckResult] = {}
    version: str = __version__


@router.get("/healthz", response_model=Health, operation_id="liveness")
async def liveness() -> Health:
    return Health(status="ok")


async def _run_check(name: str, check: ReadinessCheck, timeout_s: float) -> CheckResult:
    try:
        await asyncio.wait_for(check(), timeout=timeout_s)
    except Exception as exc:
        logger.warning("readiness check failed", extra={"check": name, "error": type(exc).__name__})
        return "failed"
    return "ok"


@router.get(
    "/readyz",
    response_model=Health,
    operation_id="readiness",
    responses={503: {"model": Health, "description": "Not ready"}},
)
async def readiness(container: ContainerDep) -> JSONResponse:
    checks = container.readiness_checks
    timeout_s = container.settings.readiness_timeout_s
    names = list(checks)
    results = await asyncio.gather(*(_run_check(n, checks[n], timeout_s) for n in names))
    outcome = dict(zip(names, results, strict=True))
    ready = bool(outcome) and all(r == "ok" for r in outcome.values())
    body = Health(status="ok" if ready else "unavailable", checks=outcome)
    return JSONResponse(body.model_dump(), status_code=200 if ready else 503)
