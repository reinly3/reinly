"""SSO for the dashboard with OpenID Connect (17.11, docs/architecture/13-sso-oidc.md).

Authorization Code flow with PKCE (S256), run by the API. The browser never sees an IdP
token or a Reinly token in a URL:

1. ``start``: state, nonce and PKCE verifier go to Redis (single use, 10 min); the browser
   is sent to the IdP.
2. ``callback``: the state is taken (once), the code is exchanged at the IdP's token endpoint,
   the ID token is verified (signature against the IdP's JWKS, ``iss``, ``aud``, ``azp``,
   ``exp``/``iat`` within 60 s, ``nonce``), and the identity is mapped to a Reinly user. A
   one-time handoff code (60 s) for that user goes to Redis and the browser returns to the
   dashboard with it in the URL fragment.
3. ``exchange``: the dashboard trades the handoff code for the usual admin tokens; the
   session is created then, so no Reinly token is ever stored in Redis.

Authentication is on the decision path: every check must pass, and any error, timeout or
unknown state ends the login (no session).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.audit.service import AuditService
from reinly_server.auth.models import User
from reinly_server.core.config import Settings
from reinly_server.core.ids import new_id

logger = logging.getLogger("reinly.auth.oidc")

STATE_TTL_S = 600
HANDOFF_TTL_S = 60
LEEWAY_S = 60
ALGORITHMS = frozenset({"RS256", "ES256", "EdDSA"})
ROLE_ORDER = ("superadmin", "approver", "auditor")
HTTP_TIMEOUT_S = 10.0


class SsoError(Exception):
    """The SSO login failed. ``reason`` is a short machine code (shown to the user)."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def pkce_challenge(verifier: str) -> str:
    return _b64url(hashlib.sha256(verifier.encode()).digest())


def safe_next(path: str | None) -> str:
    """Only same-site paths after login (no open redirect)."""
    if not path or not path.startswith("/") or path.startswith("//") or "\\" in path:
        return "/"
    return path


@dataclass
class _Cache:
    value: dict[str, Any] | None = None
    fetched_at: float = 0.0


class OidcProvider:
    """The configured IdP: discovery, JWKS, token exchange and ID token checks."""

    discovery_ttl_s = 3600.0
    jwks_min_refresh_s = 60.0

    def __init__(self, settings: Settings, http: httpx.AsyncClient | None = None) -> None:
        if not settings.oidc_issuer:
            raise SsoError("sso_not_configured")
        self.settings = settings
        self.issuer = settings.oidc_issuer
        self.client_id = settings.oidc_client_id or ""
        self._http = http
        self._discovery = _Cache()
        self._jwks = _Cache()

    async def _get_json(self, url: str) -> dict[str, Any]:
        own = self._http is None
        http = self._http or httpx.AsyncClient(timeout=HTTP_TIMEOUT_S, follow_redirects=False)
        try:
            response = await http.get(url, headers={"Accept": "application/json"})
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise SsoError("idp_unavailable", f"{url}: {type(error).__name__}") from error
        finally:
            if own:
                await http.aclose()
        if not isinstance(body, dict):
            raise SsoError("idp_unavailable", f"{url}: not a JSON object")
        return body

    async def discovery(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._discovery.value and now - self._discovery.fetched_at < self.discovery_ttl_s:
            return self._discovery.value
        doc = await self._get_json(self.issuer.rstrip("/") + "/.well-known/openid-configuration")
        if doc.get("issuer") != self.issuer:
            raise SsoError("issuer_mismatch", "discovery issuer differs from the configured one")
        for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not str(doc.get(key, "")).startswith(("https://", "http://")):
                raise SsoError("idp_unavailable", f"discovery has no {key}")
        if not self.settings.is_local and not all(
            str(doc[k]).startswith("https://")
            for k in ("authorization_endpoint", "token_endpoint", "jwks_uri")
        ):
            raise SsoError("idp_unavailable", "IdP endpoints must use https")
        self._discovery = _Cache(doc, now)
        return doc

    async def signing_key(self, kid: str | None, alg: str) -> Any:
        """The JWKS key for ``kid``; refreshes the JWKS (at most once a minute) if unknown."""
        for attempt in range(2):
            now = time.monotonic()
            stale = self._jwks.value is None or (
                attempt == 1 and now - self._jwks.fetched_at >= self.jwks_min_refresh_s
            )
            if stale:
                self._jwks = _Cache(await self._get_json((await self.discovery())["jwks_uri"]), now)
            keys = (self._jwks.value or {}).get("keys") or []
            matches = [
                k for k in keys if isinstance(k, dict) and (kid is None or k.get("kid") == kid)
            ]
            if len(matches) == 1:
                try:
                    return jwt.PyJWK(matches[0], algorithm=alg).key
                except jwt.PyJWKError as error:
                    raise SsoError("token_invalid", f"unusable signing key: {error}") from error
            if len(matches) > 1:
                raise SsoError("token_invalid", "ambiguous signing key")
        raise SsoError("token_invalid", "unknown signing key")

    async def authorize_url(self, state: str, nonce: str, verifier: str) -> str:
        doc = await self.discovery()
        query = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.settings.oidc_redirect_uri or "",
            "scope": self.settings.oidc_scopes,
            "state": state,
            "nonce": nonce,
            "code_challenge": pkce_challenge(verifier),
            "code_challenge_method": "S256",
        }
        return f"{doc['authorization_endpoint']}?{urlencode(query)}"

    async def exchange_code(self, code: str, verifier: str) -> str:
        """Code -> ID token (raw JWT), with client_secret_basic authentication."""
        doc = await self.discovery()
        secret = self.settings.oidc_client_secret
        own = self._http is None
        http = self._http or httpx.AsyncClient(timeout=HTTP_TIMEOUT_S, follow_redirects=False)
        try:
            response = await http.post(
                str(doc["token_endpoint"]),
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.settings.oidc_redirect_uri or "",
                    "code_verifier": verifier,
                },
                auth=(self.client_id, secret.get_secret_value() if secret else ""),
                headers={"Accept": "application/json"},
            )
            body = response.json() if response.content else {}
        except (httpx.HTTPError, ValueError) as error:
            raise SsoError("idp_unavailable", f"token endpoint: {type(error).__name__}") from error
        finally:
            if own:
                await http.aclose()
        if response.status_code != 200 or not isinstance(body, dict):
            raise SsoError("code_rejected", f"token endpoint answered {response.status_code}")
        token = body.get("id_token")
        if not isinstance(token, str) or not token:
            raise SsoError("token_invalid", "no id_token in the token response")
        return token

    async def verify_id_token(self, token: str, nonce: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as error:
            raise SsoError("token_invalid", "malformed id_token") from error
        alg = header.get("alg")
        if alg not in ALGORITHMS:
            raise SsoError("token_invalid", f"algorithm {alg!r} is not allowed")
        key = await self.signing_key(header.get("kid"), alg)
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key=key,
                algorithms=[alg],
                audience=self.client_id,
                issuer=self.issuer,
                leeway=LEEWAY_S,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as error:
            raise SsoError("token_invalid", f"id_token rejected: {type(error).__name__}") from error
        if claims.get("iat", 0) > time.time() + LEEWAY_S:
            raise SsoError("token_invalid", "id_token issued in the future")
        if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
            raise SsoError("token_invalid", "nonce mismatch")
        audience = claims["aud"]
        if isinstance(audience, list) and len(audience) > 1 and claims.get("azp") != self.client_id:
            raise SsoError(
                "token_invalid", "azp must be this client when there are several audiences"
            )
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise SsoError("token_invalid", "no subject")
        return claims


class OidcLogin:
    """State handling and identity mapping around :class:`OidcProvider`."""

    def __init__(
        self, settings: Settings, redis: Any, provider: OidcProvider, session: AsyncSession
    ) -> None:
        if redis is None:
            raise SsoError("unavailable", "Redis is required for SSO state")
        self.settings = settings
        self.redis = redis
        self.provider = provider
        self.session = session

    async def start(self, next_path: str | None) -> str:
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        record = json.dumps({"nonce": nonce, "verifier": verifier, "next": safe_next(next_path)})
        await self.redis.set(f"oidc:state:{state}", record, ex=STATE_TTL_S)
        return await self.provider.authorize_url(state, nonce, verifier)

    async def callback(self, code: str, state: str) -> tuple[str, str]:
        """Returns ``(handoff_code, next_path)`` for the dashboard."""
        raw = await self.redis.getdel(f"oidc:state:{state}")
        if not raw:
            raise SsoError("state_invalid", "unknown, used or expired state")
        record = json.loads(raw)
        token = await self.provider.exchange_code(code, record["verifier"])
        claims = await self.provider.verify_id_token(token, record["nonce"])
        user = await self.map_user(claims)
        handoff = secrets.token_urlsafe(32)
        await self.redis.set(f"oidc:handoff:{handoff}", user.id, ex=HANDOFF_TTL_S)
        return handoff, str(record.get("next") or "/")

    async def take_handoff(self, handoff: str) -> str:
        user_id = await self.redis.getdel(f"oidc:handoff:{handoff}")
        if not user_id:
            raise SsoError("handoff_invalid", "unknown, used or expired handoff code")
        return user_id.decode() if isinstance(user_id, bytes) else str(user_id)

    # ------------------------------------------------------------------ identity mapping

    def _role_from_groups(self, claims: dict[str, Any]) -> str | None:
        """The highest role any of the user's IdP groups maps to; None without a mapping."""
        mapping = self.settings.oidc_group_role_map
        if not mapping:
            return None
        groups = claims.get(self.settings.oidc_group_claim or "") or []
        if isinstance(groups, str):
            groups = [groups]
        roles = {mapping[g] for g in groups if isinstance(g, str) and g in mapping}
        for role in ROLE_ORDER:
            if role in roles:
                return role
        raise SsoError("no_role", "none of your groups gives access to Reinly")

    def _domain_allowed(self, email: str) -> bool:
        allowed = [d.lower().lstrip("@") for d in self.settings.oidc_allowed_email_domains]
        return not allowed or email.rsplit("@", 1)[-1] in allowed

    async def map_user(self, claims: dict[str, Any]) -> User:
        issuer, subject = self.provider.issuer, str(claims["sub"])
        role = self._role_from_groups(claims)
        user = await self.session.scalar(
            select(User)
            .where(User.oidc_issuer == issuer, User.oidc_subject == subject)
            .with_for_update()
        )
        email = str(claims.get("email") or "").strip().lower()
        verified = claims.get("email_verified") is True
        audit = AuditService(self.session)
        if user is None:
            if not (email and verified and self._domain_allowed(email)):
                raise SsoError("no_account", "no linked account and no verified, allowed e-mail")
            matches = list(
                await self.session.scalars(
                    select(User).where(User.email == email).limit(2).with_for_update()
                )
            )
            if len(matches) > 1:
                raise SsoError("no_account", "this e-mail has accounts in several tenants")
            if matches:
                user = matches[0]
                if user.oidc_subject is not None:
                    raise SsoError("identity_conflict", "account is linked to another identity")
                user.oidc_issuer, user.oidc_subject = issuer, subject
                await audit.record(
                    tenant_id=user.tenant_id,
                    event_type="auth.sso_linked",
                    actor_type="user",
                    actor_id=user.id,
                    subject_type="user",
                    subject_id=user.id,
                    data={"issuer": issuer},
                )
            elif self.settings.oidc_jit_tenant_id:
                user = User(
                    id=new_id("usr"),
                    tenant_id=self.settings.oidc_jit_tenant_id,
                    email=email,
                    display_name=str(claims.get("name") or email)[:200],
                    password_hash=None,
                    role=role or "auditor",
                    oidc_issuer=issuer,
                    oidc_subject=subject,
                )
                self.session.add(user)
                await self.session.flush()
                await audit.record(
                    tenant_id=user.tenant_id,
                    event_type="auth.sso_user_created",
                    actor_type="system",
                    actor_id="system:sso",
                    subject_type="user",
                    subject_id=user.id,
                    data={"issuer": issuer, "role": user.role},
                )
            else:
                raise SsoError("no_account", "no Reinly account for this identity")
        if user.status != "active":
            raise SsoError("disabled", "the Reinly account is disabled")
        if role is not None and role != user.role:
            await audit.record(
                tenant_id=user.tenant_id,
                event_type="user.role_changed",
                actor_type="system",
                actor_id="system:sso",
                subject_type="user",
                subject_id=user.id,
                data={"from": user.role, "to": role, "source": "idp_groups"},
            )
            user.role = role
        await self.session.flush()
        return user
