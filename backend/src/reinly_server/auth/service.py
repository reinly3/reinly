"""Authentication services (tasks 4.2.1-4.2.7, 4.2.11).

Agent side:

* :meth:`AgentAuthService.exchange_key` turns an API key into an agent token (<= 15 min).
* :meth:`AgentAuthService.authenticate` checks an agent token on every request **and** reads
  the key and agent from the database, so a revoked key or a suspended agent is refused on
  the next request (US-AUTH-03 AC1, US-AUTH-02 AC2), not when the token expires.

Admin side:

* :meth:`AdminAuthService.login` with argon2id password check, account lockout after
  repeated failures (``login_max_failures`` / ``login_lockout_s``) and a uniform answer for
  unknown e-mail, wrong password, disabled and locked accounts (no account enumeration).
* :meth:`AdminAuthService.refresh` rotates the refresh token. Presenting a refresh token that
  was already rotated or revoked revokes every session of that user (token theft signal).
* :meth:`AdminAuthService.authenticate` checks the access token and its session on each
  request; the role comes from the database, not the token.

Failures that concern a known agent or user are written to the audit log; the failure is
committed before the 401 is returned (``commit_then_raise``). Failures with no known identity
(unknown key or e-mail) have no tenant to attach to and go to the security log and the
``reinly_auth_failures`` metric instead.
"""

from __future__ import annotations

import ipaddress
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import NoReturn

from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.agents.models import Agent, AgentCredential
from reinly_server.agents.repository import AgentRepository, CredentialRepository
from reinly_server.audit.service import AuditService
from reinly_server.auth.models import User, UserSession
from reinly_server.auth.principals import AdminPrincipal, AgentPrincipal, UserRole
from reinly_server.auth.repository import SessionRepository, UserRepository
from reinly_server.core.config import Settings
from reinly_server.core.errors import ErrorCode, ReinlyError
from reinly_server.core.ids import is_valid_id, new_id
from reinly_server.core.repository import Service
from reinly_server.core.security import (
    ADMIN_AUDIENCE,
    AGENT_AUDIENCE,
    AuthError,
    Security,
    hash_password,
    new_refresh_token,
    parse_api_key,
    password_needs_rehash,
    refresh_token_digest,
    verify_password,
)

logger = logging.getLogger("reinly.auth")


class AgentStoppedError(ReinlyError):
    """403 for a suspended or deactivated agent (US-AUTH-02 AC2)."""

    def __init__(self, status: str, *, action_id: str | None = None) -> None:
        code = ErrorCode.AGENT_DEACTIVATED if status == "deactivated" else ErrorCode.AGENT_SUSPENDED
        detail = (
            "Deactivated by an administrator."
            if status == "deactivated"
            else ("Suspended by an administrator.")
        )
        super().__init__(detail, code=code, action_id=action_id)


def _now() -> datetime:
    return datetime.now(UTC)


def _ip_or_none(value: str | None) -> str | None:
    """The client address if it is a valid IP (test clients and some proxies send names)."""
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def key_is_usable(credential: AgentCredential, now: datetime) -> bool:
    if credential.revoked_at is not None and credential.revoked_at <= now:
        return False
    return not (credential.expires_at is not None and credential.expires_at <= now)


@dataclass(frozen=True)
class IssuedAgentToken:
    token: str
    expires_in: int
    agent_id: str


@dataclass(frozen=True)
class IssuedAdminTokens:
    access_token: str
    refresh_token: str
    expires_in: int
    user: User


class _AuthBase(Service):
    def __init__(self, session: AsyncSession, settings: Settings, security: Security) -> None:
        super().__init__(session)
        self.settings = settings
        self.security = security
        self.audit = AuditService(session)

    async def commit_then_raise(self, error: ReinlyError) -> NoReturn:
        """Keep the audit entry / failure counter even though the request fails."""
        await self.session.commit()
        raise error


class AgentAuthService(_AuthBase):
    def __init__(self, session: AsyncSession, settings: Settings, security: Security) -> None:
        super().__init__(session, settings, security)
        self.agents = AgentRepository(session)
        self.credentials = CredentialRepository(session)

    async def exchange_key(self, raw_key: str) -> IssuedAgentToken:
        key, prefix = parse_api_key(raw_key)
        credential = await self.credentials.get_by_prefix(prefix)
        if credential is None:
            logger.warning("agent key refused: unknown key", extra={"key_prefix": prefix})
            raise AuthError(reason="unknown_key")
        agent = await self.agents.get_in_tenant(credential.tenant_id, credential.agent_id)
        now = _now()
        reason: str | None = None
        if not self.security.api_keys.matches(key, credential.key_hash):
            reason = "wrong_secret"
        elif not key_is_usable(credential, now):
            reason = "revoked_or_expired"
        elif agent is None:
            reason = "unknown_agent"
        if reason is not None:
            await self._record(credential, "auth.agent_key_refused", {"reason": reason})
            await self.commit_then_raise(AuthError(reason=reason))
        if agent is None:  # unreachable: reason is set above; keeps the type checker honest
            raise AuthError(reason="unknown_agent")
        if agent.status != "active":
            await self._record(
                credential, "auth.agent_key_refused", {"reason": f"agent_{agent.status}"}
            )
            await self.commit_then_raise(AgentStoppedError(agent.status))

        credential.last_used_at = now
        ttl = self.settings.agent_token_ttl_s
        token, _ = self.security.tokens.sign(
            subject=agent.id,
            tenant_id=agent.tenant_id,
            audience=AGENT_AUDIENCE,
            ttl_s=ttl,
            extra={"cid": credential.id},
        )
        await self._record(credential, "auth.agent_token_issued", {"expires_in": ttl})
        return IssuedAgentToken(token=token, expires_in=ttl, agent_id=agent.id)

    async def authenticate(
        self, token: str, *, allow_stopped: bool = False
    ) -> tuple[AgentPrincipal, Agent]:
        """Check an agent token against the current key and agent state.

        ``allow_stopped`` lets a suspended agent through **only** so the proposal endpoint
        can record the attempt and block it (02-request-lifecycle.md step 5). Every other
        endpoint refuses stopped agents here.
        """
        claims = self.security.tokens.verify(token, audience=AGENT_AUDIENCE)
        credential_id = claims.extra.get("cid")
        if not isinstance(credential_id, str) or not is_valid_id(claims.subject, "agt"):
            raise AuthError(reason="bad_token")
        credential = await self.credentials.get(credential_id)
        agent = await self.agents.get_in_tenant(claims.tenant_id, claims.subject)
        if (
            credential is None
            or agent is None
            or credential.agent_id != agent.id
            or credential.tenant_id != claims.tenant_id
            or not key_is_usable(credential, _now())
        ):
            raise AuthError(reason="revoked")
        if agent.status != "active" and not allow_stopped:
            raise AgentStoppedError(agent.status)
        principal = AgentPrincipal(
            agent_id=agent.id, tenant_id=agent.tenant_id, credential_id=credential.id
        )
        return principal, agent

    async def _record(
        self, credential: AgentCredential, event: str, data: dict[str, object]
    ) -> None:
        await self.audit.record(
            tenant_id=credential.tenant_id,
            event_type=event,
            actor_type="agent",
            actor_id=credential.agent_id,
            subject_type="agent",
            subject_id=credential.agent_id,
            data={"key_id": credential.id, "key_prefix": credential.key_prefix, **data},
        )


class AdminAuthService(_AuthBase):
    def __init__(self, session: AsyncSession, settings: Settings, security: Security) -> None:
        super().__init__(session, settings, security)
        self.users = UserRepository(session)
        self.sessions = SessionRepository(session)

    # ------------------------------------------------------------ login

    async def login(
        self, email: str, password: str, *, ip: str | None, user_agent: str | None
    ) -> IssuedAdminTokens:
        email = email.strip().lower()
        if self.settings.oidc_require_sso and email not in {
            e.strip().lower() for e in self.settings.oidc_break_glass_emails
        }:
            logger.warning("admin password login refused: SSO is required")
            raise AuthError("sign in with single sign-on", reason="sso_required")
        matches = await self.users.find_by_email(email)
        user = matches[0] if len(matches) == 1 else None  # ambiguous across tenants: refuse
        password_ok = await verify_password(user.password_hash if user else None, password)
        now = _now()
        if user is None:
            logger.warning("admin login refused: unknown e-mail")
            raise AuthError(reason="unknown_user")

        if user.locked_until is not None and user.locked_until > now:
            await self._record_user(user, "auth.login_refused", {"reason": "locked"})
            await self.commit_then_raise(AuthError(reason="locked"))
        if user.status != "active":
            await self._record_user(user, "auth.login_refused", {"reason": "disabled"})
            await self.commit_then_raise(AuthError(reason="disabled"))
        if not password_ok:
            user.failed_login_count += 1
            locked = user.failed_login_count >= self.settings.login_max_failures
            if locked:
                user.locked_until = now + timedelta(seconds=self.settings.login_lockout_s)
                user.failed_login_count = 0
            await self._record_user(
                user,
                "auth.login_failed",
                {
                    "locked": locked,
                    "locked_until": user.locked_until.isoformat()
                    if locked and user.locked_until
                    else None,
                },
            )
            await self.commit_then_raise(AuthError(reason="wrong_password"))

        user.failed_login_count = 0
        user.locked_until = None
        user.last_login_at = now
        if user.password_hash and password_needs_rehash(user.password_hash):
            user.password_hash = await hash_password(password, validate=False)
        session = await self._new_session(user, now, expires_at=None, ip=ip, user_agent=user_agent)
        data: dict[str, object] = {"session_id": session.id, "method": "password"}
        if self.settings.oidc_require_sso:
            data["break_glass"] = True  # password login while SSO is required: worth a look
        await self._record_user(user, "auth.login_succeeded", data)
        return session.tokens

    async def sso_login(
        self, user_id: str, *, ip: str | None, user_agent: str | None
    ) -> IssuedAdminTokens:
        """Session for a user the OIDC callback verified (17.11). Fails closed."""
        user = await self.users.get(user_id)
        if user is None:
            raise AuthError(reason="unknown_user")
        if user.status != "active":
            await self._record_user(user, "auth.login_refused", {"reason": "disabled"})
            await self.commit_then_raise(AuthError(reason="disabled"))
        now = _now()
        user.last_login_at = now
        session = await self._new_session(user, now, expires_at=None, ip=ip, user_agent=user_agent)
        await self._record_user(
            user, "auth.login_succeeded", {"session_id": session.id, "method": "oidc"}
        )
        return session.tokens

    # ------------------------------------------------------------ refresh / logout

    async def refresh(
        self, refresh_token: str, *, ip: str | None, user_agent: str | None
    ) -> IssuedAdminTokens:
        now = _now()
        current = await self.sessions.get_by_refresh_digest(refresh_token_digest(refresh_token))
        if current is None:
            logger.warning("admin refresh refused: unknown refresh token")
            raise AuthError(reason="unknown_refresh_token")
        user = await self.users.get(current.user_id)
        if user is None:
            raise AuthError(reason="unknown_user")
        if current.revoked_at is not None:
            # A rotated or logged-out refresh token came back: assume it was stolen.
            revoked = await self.sessions.revoke_all_for_user(user.id, now)
            await self._record_user(
                user,
                "auth.refresh_reuse_detected",
                {"session_id": current.id, "revoked_sessions": revoked},
            )
            await self.commit_then_raise(AuthError(reason="refresh_reuse"))
        if current.expires_at <= now or user.status != "active":
            raise AuthError(reason="expired_or_disabled")
        current.revoked_at = now
        issued = await self._new_session(
            user, now, expires_at=current.expires_at, ip=ip, user_agent=user_agent
        )
        await self._record_user(
            user, "auth.session_refreshed", {"old_session_id": current.id, "session_id": issued.id}
        )
        return issued.tokens

    async def logout(self, principal: AdminPrincipal) -> None:
        session = await self.sessions.get(principal.session_id)
        if session is not None and session.revoked_at is None:
            session.revoked_at = _now()
        await self.audit.record(
            tenant_id=principal.tenant_id,
            event_type="auth.logout",
            actor_type="user",
            actor_id=principal.user_id,
            subject_type="user",
            subject_id=principal.user_id,
            data={"session_id": principal.session_id},
        )

    # ------------------------------------------------------------ per request

    async def authenticate(self, token: str) -> AdminPrincipal:
        claims = self.security.tokens.verify(token, audience=ADMIN_AUDIENCE)
        session_id = claims.extra.get("sid")
        if not isinstance(session_id, str) or not is_valid_id(claims.subject, "usr"):
            raise AuthError(reason="bad_token")
        session = await self.sessions.get(session_id)
        user = await self.users.get_in_tenant(claims.tenant_id, claims.subject)
        now = _now()
        if (
            session is None
            or user is None
            or session.user_id != user.id
            or session.revoked_at is not None
            or session.expires_at <= now
            or user.status != "active"
        ):
            raise AuthError(reason="session_ended")
        role: UserRole = user.role  # type: ignore[assignment]
        return AdminPrincipal(
            user_id=user.id, tenant_id=user.tenant_id, role=role, session_id=session.id
        )

    # ------------------------------------------------------------ helpers

    async def _new_session(
        self,
        user: User,
        now: datetime,
        *,
        expires_at: datetime | None,
        ip: str | None,
        user_agent: str | None,
    ) -> _NewSession:
        refresh, digest = new_refresh_token()
        session = UserSession(
            id=new_id("ses"),
            user_id=user.id,
            refresh_token_hash=digest,
            created_at=now,
            expires_at=expires_at
            or now + timedelta(seconds=self.settings.admin_refresh_token_ttl_s),
            revoked_at=None,
            user_agent=(user_agent or "")[:512] or None,
            ip=_ip_or_none(ip),
        )
        await self.sessions.add(session)
        ttl = self.settings.admin_access_token_ttl_s
        access, _ = self.security.tokens.sign(
            subject=user.id,
            tenant_id=user.tenant_id,
            audience=ADMIN_AUDIENCE,
            ttl_s=ttl,
            extra={"sid": session.id},
        )
        return _NewSession(
            id=session.id,
            tokens=IssuedAdminTokens(
                access_token=access, refresh_token=refresh, expires_in=ttl, user=user
            ),
        )

    async def _record_user(self, user: User, event: str, data: dict[str, object]) -> None:
        await self.audit.record(
            tenant_id=user.tenant_id,
            event_type=event,
            actor_type="user",
            actor_id=user.id,
            subject_type="user",
            subject_id=user.id,
            data=data,
        )


@dataclass(frozen=True)
class _NewSession:
    id: str
    tokens: IssuedAdminTokens
