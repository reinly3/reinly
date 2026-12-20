"""Gateway HTTP API (internal network only).

``POST /internal/v1/execute`` ``{"action_id", "token"}`` -> the outcome, or
``403 {"code": "GATEWAY_REJECTED", "reason"}`` / ``503 {"code": "EXECUTOR_UNAVAILABLE"}``.
``POST /internal/v1/cancel`` ``{"token"}`` (signed by the control plane) cancels running
executions for the kill switch. ``GET /internal/v1/health``. There is nothing else: no agent
ever talks to the gateway.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from reinly_gateway.config import GatewaySettings, get_gateway_settings
from reinly_gateway.service import ExecutorMissing, Gateway, GatewayRejected
from reinly_server.core.db import create_session_factory
from reinly_server.tokens.execution import (
    TokenRejected,
    public_keys_from_jwks,
    verify_control_token,
)

logger = logging.getLogger("reinly.gateway")


class ExecuteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_id: str = Field(pattern=r"^act_[0-9A-HJKMNP-TV-Z]{26}$")
    token: str = Field(min_length=20, max_length=8192)


class CancelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=20, max_length=8192)


async def load_keys(settings: GatewaySettings) -> dict[str, Any]:
    if settings.jwks:
        return public_keys_from_jwks(settings.jwks)
    if settings.jwks_url:
        async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
            response = await client.get(settings.jwks_url)
            response.raise_for_status()
            return public_keys_from_jwks(response.json())
    return {}


def create_gateway_app(
    settings: GatewaySettings | None = None, gateway: Gateway | None = None
) -> FastAPI:
    settings = settings or get_gateway_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = None
        redis = None
        if gateway is None:
            engine = create_async_engine(settings.database_url.get_secret_value(), pool_size=5)
            redis = (
                Redis.from_url(settings.redis_url.get_secret_value())
                if settings.redis_url
                else None
            )
            keys = await load_keys(settings)
            if not keys:
                logger.error("no control-plane public keys: every execution will be refused")
            app.state.gateway = Gateway(settings, create_session_factory(engine), keys, redis)
        else:
            app.state.gateway = gateway
        try:
            yield
        finally:
            if redis is not None:
                await redis.aclose()
            if engine is not None:
                await engine.dispose()

    app = FastAPI(title="Reinly execution gateway", lifespan=lifespan, docs_url=None,
                  redoc_url=None, openapi_url=None)  # fmt: skip

    @app.get("/internal/v1/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/internal/v1/cancel")
    async def cancel(body: CancelBody) -> JSONResponse:
        """Kill switch: cancel running executions. Needs a signed control token (11.8)."""
        current: Gateway = app.state.gateway
        try:
            tenant_id, agent_ids = verify_control_token(body.token, current.keys)
        except TokenRejected as error:
            return JSONResponse({"code": "GATEWAY_REJECTED", "reason": error.reason}, 403)
        return JSONResponse({"cancelled": current.cancel(tenant_id, agent_ids)}, 200)

    @app.post("/internal/v1/execute")
    async def execute(body: ExecuteBody) -> JSONResponse:
        current: Gateway = app.state.gateway
        try:
            outcome = await current.execute(body.action_id, body.token)
        except GatewayRejected as error:
            return JSONResponse({"code": "GATEWAY_REJECTED", "reason": error.reason}, 403)
        except ExecutorMissing as error:
            return JSONResponse({"code": "EXECUTOR_UNAVAILABLE", "reason": error.reason}, 503)
        except Exception:  # never leak internals; the control plane treats it as failed
            logger.exception("gateway error", extra={"action_id": body.action_id})
            return JSONResponse({"code": "EXECUTOR_UNAVAILABLE", "reason": "gateway error"}, 503)
        return JSONResponse(outcome.as_dict(), 200)

    return app
