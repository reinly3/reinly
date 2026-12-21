"""Authentication endpoints (OpenAPI tags agent-auth, admin-auth)."""

from __future__ import annotations

import logging
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from reinly_server.auth.deps import (
    AdminAuthDep,
    AgentAuthDep,
    Authorization,
    CurrentAdmin,
    count_auth_failure,
)
from reinly_server.auth.oidc import OidcLogin, SsoError
from reinly_server.auth.schemas import (
    AdminTokens,
    AgentTokenResponse,
    LoginRequest,
    RefreshRequest,
    UserOut,
)
from reinly_server.auth.service import IssuedAdminTokens
from reinly_server.core.container import Container
from reinly_server.core.deps import ContainerDep, SessionDep
from reinly_server.core.errors import (
    ErrorCode,
    GovernanceUnavailableError,
    NotFoundError,
    ReinlyError,
)
from reinly_server.core.rate_limit import RateLimiter
from reinly_server.core.security import AuthError, bearer_token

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


# ------------------------------------------------------------------ SSO / OIDC (17.11)


class SsoConfig(BaseModel):
    enabled: bool
    label: str
    password_login: bool


class SsoExchange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    handoff: str = Field(min_length=20, max_length=200)


def _dashboard(container: Container, path: str) -> str:
    base = (container.settings.dashboard_url or "").rstrip("/")
    return f"{base}{path}"


@router.get(
    "/v1/admin/auth/oidc/config",
    operation_id="getSsoConfig",
    tags=["admin-auth"],
    summary="Whether single sign-on is available, for the sign-in page",
    response_model=SsoConfig,
)
async def sso_config(container: ContainerDep) -> SsoConfig:
    settings = container.settings
    return SsoConfig(
        enabled=bool(settings.oidc_issuer),
        label=settings.oidc_label,
        password_login=not settings.oidc_require_sso,
    )


@router.get(
    "/v1/admin/auth/oidc/start",
    operation_id="startSso",
    tags=["admin-auth"],
    summary="Start single sign-on: redirects to the identity provider",
    status_code=302,
    response_class=RedirectResponse,
)
async def sso_start(
    request: Request,
    container: ContainerDep,
    session: SessionDep,
    next: Annotated[str | None, Query(max_length=500)] = None,
) -> RedirectResponse:
    await _limit_login_attempts(request, container)
    provider = container.oidc_provider()
    if provider is None:
        raise NotFoundError("single sign-on is not configured")
    try:
        url = await OidcLogin(container.settings, container.redis, provider, session).start(next)
    except SsoError as error:
        logger.warning("SSO start failed", extra={"reason": error.reason, "detail": str(error)})
        return RedirectResponse(_dashboard(container, f"/login?sso_error={error.reason}"), 302)
    return RedirectResponse(url, 302)


@router.get(
    "/v1/admin/auth/oidc/callback",
    operation_id="ssoCallback",
    tags=["admin-auth"],
    summary="Identity provider callback: verifies the login and returns to the dashboard",
    status_code=302,
    response_class=RedirectResponse,
)
async def sso_callback(
    request: Request,
    container: ContainerDep,
    session: SessionDep,
    code: Annotated[str | None, Query(max_length=4096)] = None,
    state: Annotated[str | None, Query(max_length=200)] = None,
    error: Annotated[str | None, Query(max_length=200)] = None,
) -> RedirectResponse:
    await _limit_login_attempts(request, container)
    provider = container.oidc_provider()
    if provider is None:
        raise NotFoundError("single sign-on is not configured")
    try:
        if error or not code or not state:
            raise SsoError("idp_error" if error else "state_invalid", error or "missing code/state")
        login = OidcLogin(container.settings, container.redis, provider, session)
        handoff, next_path = await login.callback(code, state)
    except SsoError as failure:
        count_auth_failure(request, "admin", ReinlyError(code=ErrorCode.AUTH_INVALID_CREDENTIALS))
        logger.warning("SSO login failed", extra={"reason": failure.reason, "detail": str(failure)})
        await session.rollback()  # a failed login keeps nothing (no half-linked account)
        return RedirectResponse(_dashboard(container, f"/login?sso_error={failure.reason}"), 302)
    fragment = urlencode({"handoff": handoff, "next": next_path})
    return RedirectResponse(_dashboard(container, f"/login/sso#{fragment}"), 302)


@router.post(
    "/v1/admin/auth/oidc/exchange",
    operation_id="exchangeSsoHandoff",
    tags=["admin-auth"],
    summary="Trade the one-time SSO handoff code for admin tokens",
    response_model=AdminTokens,
)
async def sso_exchange(
    request: Request, body: SsoExchange, service: AdminAuthDep, container: ContainerDep
) -> AdminTokens:
    await _limit_login_attempts(request, container)
    provider = container.oidc_provider()
    if provider is None:
        raise NotFoundError("single sign-on is not configured")
    try:
        login = OidcLogin(container.settings, container.redis, provider, service.session)
        user_id = await login.take_handoff(body.handoff)
        issued = await service.sso_login(
            user_id, ip=_client_ip(request), user_agent=request.headers.get("user-agent")
        )
    except SsoError as failure:
        raise AuthError("single sign-on failed", reason=failure.reason) from failure
    return _tokens(issued)
