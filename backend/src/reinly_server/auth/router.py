"""Authentication endpoints (OpenAPI tags agent-auth, admin-auth)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request, Response

from reinly_server.auth.deps import (
    AdminAuthDep,
    AgentAuthDep,
    Authorization,
    CurrentAdmin,
    count_auth_failure,
)
from reinly_server.auth.schemas import (
    AdminTokens,
    AgentTokenResponse,
    LoginRequest,
    RefreshRequest,
    UserOut,
)
from reinly_server.auth.service import IssuedAdminTokens
from reinly_server.core.deps import ContainerDep
from reinly_server.core.errors import ErrorCode, GovernanceUnavailableError, ReinlyError
from reinly_server.core.rate_limit import RateLimiter
from reinly_server.core.security import bearer_token

logger = logging.getLogger("reinly.auth")
router = APIRouter()


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _tokens(issued: IssuedAdminTokens) -> AdminTokens:
    return AdminTokens(
        access_token=issued.access_token,
        refresh_token=issued.refresh_token,
        expires_in=issued.expires_in,
        user=UserOut.of(issued.user),
    )


async def _limit_login_attempts(request: Request, container: ContainerDep) -> None:
    """Per-IP limit on login and refresh attempts (US-AUTH-04 AC2), on top of account lockout.

    Fails closed like the global rate limiter: no Redis, no login (except local/test with
    ``rate_limit_on_redis_error=allow``).
    """
    settings = container.settings
    if container.redis is None:
        raise GovernanceUnavailableError("login rate limiter unavailable")
    limiter = RateLimiter(container.redis, settings.login_attempts_per_minute, prefix="rl-login")
    try:
        result = await limiter.hit(f"ip:{_client_ip(request) or 'unknown'}")
    except Exception as exc:
        logger.warning("login rate limiter unavailable", exc_info=True)
        if settings.rate_limit_on_redis_error == "allow" and settings.is_local:
            return
        raise GovernanceUnavailableError("login rate limiter unavailable") from exc
    if not result.allowed:
        count_auth_failure(request, "admin", ReinlyError(code=ErrorCode.RATE_LIMITED))
        raise ReinlyError(
            "too many login attempts; try again later",
            code=ErrorCode.RATE_LIMITED,
            headers={"Retry-After": str(result.retry_after_s)},
        )


@router.post(
    "/v1/auth/token",
    operation_id="exchangeAgentToken",
    tags=["agent-auth"],
    summary="Exchange an agent API key for a short-lived agent token",
    response_model=AgentTokenResponse,
)
async def exchange_agent_token(
    request: Request, service: AgentAuthDep, authorization: Authorization = None
) -> AgentTokenResponse:
    try:
        issued = await service.exchange_key(bearer_token(authorization))
    except ReinlyError as error:
        count_auth_failure(request, "agent", error)
        raise
    return AgentTokenResponse(
        access_token=issued.token, expires_in=issued.expires_in, agent_id=issued.agent_id
    )


@router.post(
    "/v1/admin/auth/login",
    operation_id="adminLogin",
    tags=["admin-auth"],
    response_model=AdminTokens,
)
async def admin_login(
    request: Request, body: LoginRequest, service: AdminAuthDep, container: ContainerDep
) -> AdminTokens:
    await _limit_login_attempts(request, container)
    try:
        issued = await service.login(
            body.email,
            body.password,
            ip=_client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except ReinlyError as error:
        count_auth_failure(request, "admin", error)
        raise
    return _tokens(issued)


@router.post(
    "/v1/admin/auth/refresh",
    operation_id="adminRefresh",
    tags=["admin-auth"],
    response_model=AdminTokens,
)
async def admin_refresh(
    request: Request, body: RefreshRequest, service: AdminAuthDep, container: ContainerDep
) -> AdminTokens:
    await _limit_login_attempts(request, container)
    try:
        issued = await service.refresh(
            body.refresh_token,
            ip=_client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except ReinlyError as error:
        count_auth_failure(request, "admin", error)
        raise
    return _tokens(issued)


@router.post(
    "/v1/admin/auth/logout",
    operation_id="adminLogout",
    tags=["admin-auth"],
    status_code=204,
    response_class=Response,
)
async def admin_logout(admin: CurrentAdmin, service: AdminAuthDep) -> Response:
    await service.logout(admin)
    return Response(status_code=204)
