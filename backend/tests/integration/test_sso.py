"""Dashboard SSO with OpenID Connect against a fake identity provider (17.11).

The IdP is an ``httpx.MockTransport`` with a real RSA key, discovery, JWKS and a token
endpoint, so the API does the whole Authorization Code + PKCE flow and verifies real
signatures. Every check in docs/architecture/13-sso-oidc.md §5 has a test that it fails
closed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.audit.models import AuditLog
from reinly_server.auth.models import User
from reinly_server.auth.oidc import pkce_challenge, safe_next

from .auth_helpers import (
    World,
    api_client,
    assert_matches,
    assert_problem,
    bearer,
    make_world,
    run_db,
    settings_for_test,
)

ISSUER = "https://idp.example.test"
CLIENT_ID = "reinly-dashboard"
DASHBOARD = "https://dash.example.test"
FAKE_CLIENT_SECRET = "fake-client-" + "secret-not-real"
REDIRECT = "https://api.example.test/v1/admin/auth/oidc/callback"


@dataclass
class FakeIdP:
    """Discovery, JWKS and a token endpoint; ``claims`` shape the next ID token."""

    key: Any = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    kid: str = "key-1"
    claims: dict[str, Any] = field(default_factory=dict)
    issued: list[dict[str, Any]] = field(default_factory=list)
    token_requests: list[dict[str, Any]] = field(default_factory=list)
    nonces: dict[str, str] = field(default_factory=dict)  # code -> nonce
    verifiers: dict[str, str] = field(default_factory=dict)  # code -> PKCE challenge
    tamper: (
        Callable[[dict[str, Any], dict[str, Any]], tuple[dict[str, Any], dict[str, Any]]] | None
    ) = None
    sign_with: Any = None  # another key, to forge signatures
    alg: str = "RS256"

    def jwk(self) -> dict[str, Any]:
        data = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {**data, "kid": self.kid, "use": "sig", "alg": "RS256"}

    def authorize(self, url: str, sub: str = "idp-user-1") -> str:
        """What the IdP would do after the user signs in: a code for this request."""
        query = parse_qs(urlsplit(url).query)
        code = f"code-{uuid.uuid4().hex}"
        self.nonces[code] = query["nonce"][0]
        self.verifiers[code] = query["code_challenge"][0]
        self.claims.setdefault("sub", sub)
        return code

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == f"{ISSUER}/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{ISSUER}/authorize",
                    "token_endpoint": f"{ISSUER}/token",
                    "jwks_uri": f"{ISSUER}/jwks",
                },
            )
        if url == f"{ISSUER}/jwks":
            return httpx.Response(200, json={"keys": [self.jwk()]})
        if url == f"{ISSUER}/token":
            form = parse_qs(request.content.decode())
            self.token_requests.append({"form": form, "auth": request.headers.get("authorization")})
            code = form["code"][0]
            if code not in self.nonces:
                return httpx.Response(400, json={"error": "invalid_grant"})
            if pkce_challenge(form["code_verifier"][0]) != self.verifiers[code]:
                return httpx.Response(
                    400, json={"error": "invalid_grant", "error_description": "PKCE"}
                )
            now = int(time.time())
            claims = {
                "iss": ISSUER,
                "aud": CLIENT_ID,
                "iat": now,
                "exp": now + 300,
                "nonce": self.nonces.pop(code),
                **self.claims,
            }
            header = {"kid": self.kid}
            if self.tamper:
                claims, header = self.tamper(claims, header)
            token = jwt.encode(
                claims, self.sign_with or self.key, algorithm=self.alg, headers=header
            )
            self.issued.append(claims)
            return httpx.Response(
                200, json={"id_token": token, "access_token": "x", "token_type": "Bearer"}
            )
        return httpx.Response(404)


@dataclass
class Setup:
    client: TestClient
    world: World
    idp: FakeIdP


def sso_settings(**extra: Any) -> Any:
    return settings_for_test(
        oidc_issuer=ISSUER,
        oidc_client_id=CLIENT_ID,
        oidc_client_secret=FAKE_CLIENT_SECRET,
        oidc_redirect_uri=REDIRECT,
        dashboard_url=DASHBOARD,
        **extra,
    )


@pytest.fixture
def make_setup() -> Iterator[Callable[..., Setup]]:
    clients: list[Any] = []

    def build(**extra: Any) -> Setup:
        world = make_world()
        idp = FakeIdP()
        context = api_client(sso_settings(**extra))
        client = context.__enter__()
        clients.append(context)
        container = client.app.state.container  # type: ignore[attr-defined]
        container.integrations_http = httpx.AsyncClient(transport=httpx.MockTransport(idp.handler))
        container._oidc = None  # rebuilt with the fake IdP
        return Setup(client, world, idp)

    yield build
    for context in clients:
        context.__exit__(None, None, None)


def sign_in(s: Setup, claims: dict[str, Any], next_path: str = "/approvals") -> httpx.Response:
    """The whole browser dance; returns the callback's redirect."""
    start = s.client.get(
        "/v1/admin/auth/oidc/start", params={"next": next_path}, follow_redirects=False
    )
    assert start.status_code == 302, start.text
    authorize = start.headers["location"]
    assert authorize.startswith(f"{ISSUER}/authorize?")
    s.idp.claims = dict(claims)
    code = s.idp.authorize(authorize)
    state = parse_qs(urlsplit(authorize).query)["state"][0]
    return s.client.get(
        "/v1/admin/auth/oidc/callback",
        params={"code": code, "state": state},
        follow_redirects=False,
    )


def handoff_from(response: httpx.Response) -> dict[str, str]:
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith(f"{DASHBOARD}/login/sso#"), location
    return {k: v[0] for k, v in parse_qs(urlsplit(location).fragment).items()}


def error_from(response: httpx.Response) -> str:
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith(f"{DASHBOARD}/login?sso_error="), location
    return parse_qs(urlsplit(location).query)["sso_error"][0]


def person(s: Setup, role: str = "approver") -> Any:
    return s.world.users[role]


def claims_for(user: Any, **extra: Any) -> dict[str, Any]:
    return {
        "sub": f"sub-{uuid.uuid4().hex[:8]}",
        "email": user.email,
        "email_verified": True,
        "name": "Ana",
        **extra,
    }


def db_user(user_id: str) -> User:
    async def work(session: AsyncSession) -> User:
        row = await session.get(User, user_id)
        assert row is not None
        session.expunge(row)
        return row

    return run_db(work)


def test_config_endpoint_says_whether_sso_is_on(make_setup: Callable[..., Setup]) -> None:
    s = make_setup()
    body = s.client.get("/v1/admin/auth/oidc/config")
    assert_matches("SsoConfig", body)
    assert body.json() == {"enabled": True, "label": "Single sign-on", "password_login": True}
    with api_client(settings_for_test()) as plain:
        assert plain.get("/v1/admin/auth/oidc/config").json()["enabled"] is False
        assert_problem(
            plain.get("/v1/admin/auth/oidc/start", follow_redirects=False), 404, "NOT_FOUND"
        )


def test_full_login_links_the_account_and_issues_normal_tokens(
    make_setup: Callable[..., Setup],
) -> None:
    s = make_setup()
    ana = person(s)
    claims = claims_for(ana)
    handoff = handoff_from(sign_in(s, claims))
    assert handoff["next"] == "/approvals"
    # PKCE and client authentication reached the IdP
    sent = s.idp.token_requests[-1]
    assert sent["form"]["redirect_uri"] == [REDIRECT]
    assert sent["auth"].startswith("Basic ")
    tokens = s.client.post("/v1/admin/auth/oidc/exchange", json={"handoff": handoff["handoff"]})
    assert tokens.status_code == 200, tokens.text
    assert_matches("AdminTokens", tokens)
    assert tokens.json()["user"]["email"] == ana.email
    usable = s.client.get("/v1/agents", headers=bearer(tokens.json()["access_token"]))
    assert usable.status_code == 200
    user = db_user(ana.user_id)
    assert (user.oidc_issuer, user.oidc_subject) == (ISSUER, claims["sub"])
    # The handoff code is single use
    again = s.client.post("/v1/admin/auth/oidc/exchange", json={"handoff": handoff["handoff"]})
    assert_problem(again, 401, "AUTH_INVALID_CREDENTIALS")
    # Next time the (iss, sub) pair finds the user even if the e-mail changed at the IdP
    later = handoff_from(sign_in(s, {**claims, "email": "renamed@example.test"}))
    assert (
        s.client.post(
            "/v1/admin/auth/oidc/exchange", json={"handoff": later["handoff"]}
        ).status_code
        == 200
    )

    async def events(session: AsyncSession) -> list[tuple[str, Any]]:
        rows = await session.execute(
            select(AuditLog.event_type, AuditLog.data)
            .where(AuditLog.subject_id == ana.user_id)
            .order_by(AuditLog.id)
        )
        return [(e, d) for e, d in rows.all()]

    logged = run_db(events)
    assert ("auth.sso_linked", {"issuer": ISSUER}) in logged
    assert any(e == "auth.login_succeeded" and d.get("method") == "oidc" for e, d in logged)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda c, h: ({**c, "aud": "someone-else"}, h), "token_invalid"),
        (lambda c, h: ({**c, "iss": "https://evil.example.test"}, h), "token_invalid"),
        (lambda c, h: ({**c, "exp": int(time.time()) - 120}, h), "token_invalid"),
        (
            lambda c, h: ({**c, "iat": int(time.time()) + 600, "exp": int(time.time()) + 900}, h),
            "token_invalid",
        ),
        (lambda c, h: ({**c, "nonce": "replayed"}, h), "token_invalid"),
        (lambda c, h: ({k: v for k, v in c.items() if k != "exp"}, h), "token_invalid"),
        (lambda c, h: ({**c, "aud": [CLIENT_ID, "other"], "azp": "other"}, h), "token_invalid"),
        (lambda c, h: (c, {**h, "kid": "unknown-key"}), "token_invalid"),
    ],
    ids=["audience", "issuer", "expired", "future-iat", "nonce", "no-exp", "azp", "unknown-kid"],
)
def test_bad_id_tokens_are_refused(
    make_setup: Callable[..., Setup], change: Any, reason: str
) -> None:
    s = make_setup()
    s.idp.tamper = change
    assert error_from(sign_in(s, claims_for(person(s)))) == reason
    assert db_user(person(s).user_id).oidc_subject is None  # nothing was linked


def test_forged_signature_and_weak_algorithms_are_refused(make_setup: Callable[..., Setup]) -> None:
    s = make_setup()
    s.idp.sign_with = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert error_from(sign_in(s, claims_for(person(s)))) == "token_invalid"
    s.idp.sign_with, s.idp.alg = "a-shared-secret-of-sufficient-length-0123", "HS256"
    assert error_from(sign_in(s, claims_for(person(s)))) == "token_invalid"
    s.idp.alg, s.idp.sign_with = "none", None

    def unsigned(
        claims: dict[str, Any], header: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        return claims, header

    s.idp.tamper = unsigned
    original = jwt.encode
    try:
        jwt.encode = lambda claims, key, algorithm, headers: original(
            claims, None, algorithm="none", headers=headers
        )  # type: ignore[assignment]
        assert error_from(sign_in(s, claims_for(person(s)))) == "token_invalid"
    finally:
        jwt.encode = original  # type: ignore[assignment]


def test_state_is_single_use_and_must_exist(make_setup: Callable[..., Setup]) -> None:
    s = make_setup()
    start = s.client.get("/v1/admin/auth/oidc/start", follow_redirects=False)
    authorize = start.headers["location"]
    s.idp.claims = claims_for(person(s))
    code = s.idp.authorize(authorize)
    state = parse_qs(urlsplit(authorize).query)["state"][0]
    first = s.client.get(
        "/v1/admin/auth/oidc/callback",
        params={"code": code, "state": state},
        follow_redirects=False,
    )
    handoff_from(first)
    replay = s.client.get(
        "/v1/admin/auth/oidc/callback",
        params={"code": code, "state": state},
        follow_redirects=False,
    )
    assert error_from(replay) == "state_invalid"
    forged = s.client.get(
        "/v1/admin/auth/oidc/callback",
        params={"code": code, "state": "made-up"},
        follow_redirects=False,
    )
    assert error_from(forged) == "state_invalid"
    denied = s.client.get(
        "/v1/admin/auth/oidc/callback", params={"error": "access_denied"}, follow_redirects=False
    )
    assert error_from(denied) == "idp_error"


def test_pkce_is_s256_and_bound_to_the_session(make_setup: Callable[..., Setup]) -> None:
    s = make_setup()
    start = s.client.get("/v1/admin/auth/oidc/start", follow_redirects=False)
    query = parse_qs(urlsplit(start.headers["location"]).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["response_type"] == ["code"]
    assert query["client_id"] == [CLIENT_ID]
    assert query["redirect_uri"] == [REDIRECT]
    # A code issued for another login (different PKCE challenge) is refused by the IdP
    s.idp.claims = claims_for(person(s))
    code = s.idp.authorize(start.headers["location"])
    s.idp.verifiers[code] = (
        base64.urlsafe_b64encode(hashlib.sha256(b"other").digest()).rstrip(b"=").decode()
    )
    state = query["state"][0]
    response = s.client.get(
        "/v1/admin/auth/oidc/callback",
        params={"code": code, "state": state},
        follow_redirects=False,
    )
    assert error_from(response) == "code_rejected"


def test_unverified_or_unknown_emails_do_not_get_in(make_setup: Callable[..., Setup]) -> None:
    s = make_setup()
    assert error_from(sign_in(s, claims_for(person(s), email_verified=False))) == "no_account"
    assert (
        error_from(
            sign_in(s, {"sub": "x", "email": "stranger@example.test", "email_verified": True})
        )
        == "no_account"
    )


def test_allowed_domains_and_disabled_accounts(make_setup: Callable[..., Setup]) -> None:
    s = make_setup(oidc_allowed_email_domains=["corp.example.test"])
    assert (
        error_from(sign_in(s, claims_for(person(s)))) == "no_account"
    )  # example.com isn't allowed

    s2 = make_setup()
    ana = person(s2)

    async def disable(session: AsyncSession) -> None:
        user = await session.get(User, ana.user_id)
        assert user is not None
        user.status = "disabled"

    run_db(disable)
    assert error_from(sign_in(s2, claims_for(ana))) == "disabled"


def test_identity_conflicts_are_refused(make_setup: Callable[..., Setup]) -> None:
    s = make_setup()
    ana = person(s)
    handoff_from(sign_in(s, claims_for(ana, sub="first-subject")))
    # Same e-mail, another IdP subject: not silently re-linked
    assert error_from(sign_in(s, claims_for(ana, sub="second-subject"))) == "identity_conflict"


def test_group_mapping_sets_the_role_each_login(make_setup: Callable[..., Setup]) -> None:
    s = make_setup(
        oidc_group_claim="groups",
        oidc_group_role_map={"reinly-approvers": "approver", "reinly-readers": "auditor"},
    )
    ana = person(s)
    claims = claims_for(ana, groups=["reinly-readers"])
    handoff_from(sign_in(s, claims))
    assert db_user(ana.user_id).role == "auditor"
    handoff_from(sign_in(s, {**claims, "groups": ["reinly-readers", "reinly-approvers"]}))
    assert db_user(ana.user_id).role == "approver"
    assert error_from(sign_in(s, {**claims, "groups": ["marketing"]})) == "no_role"


def test_just_in_time_users_get_least_privilege(make_setup: Callable[..., Setup]) -> None:
    world = make_world()
    s = make_setup(oidc_jit_tenant_id=world.tenant_id, oidc_allowed_email_domains=["example.test"])
    email = f"new-{uuid.uuid4().hex[:8]}@example.test"
    handoff = handoff_from(sign_in(s, {"sub": "jit-1", "email": email, "email_verified": True}))
    tokens = s.client.post(
        "/v1/admin/auth/oidc/exchange", json={"handoff": handoff["handoff"]}
    ).json()
    assert tokens["user"]["role"] == "auditor"

    async def created(session: AsyncSession) -> User:
        user = await session.scalar(select(User).where(User.email == email))
        assert user is not None
        session.expunge(user)
        return user

    user = run_db(created)
    assert (user.tenant_id, user.password_hash) == (world.tenant_id, None)


def test_require_sso_blocks_password_login_except_break_glass(
    make_setup: Callable[..., Setup],
) -> None:
    world = make_world()
    admin = world.users["superadmin"]
    s = make_setup(oidc_require_sso=True, oidc_break_glass_emails=[admin.email])
    s.world = world
    assert s.client.get("/v1/admin/auth/oidc/config").json()["password_login"] is False
    approver = world.users["approver"]
    refused = s.client.post(
        "/v1/admin/auth/login", json={"email": approver.email, "password": approver.password}
    )
    assert_problem(refused, 401, "AUTH_INVALID_CREDENTIALS")
    allowed = s.client.post(
        "/v1/admin/auth/login", json={"email": admin.email, "password": admin.password}
    )
    assert allowed.status_code == 200

    async def flagged(session: AsyncSession) -> Any:
        return await session.scalar(
            select(AuditLog.data).where(
                AuditLog.subject_id == admin.user_id, AuditLog.event_type == "auth.login_succeeded"
            )
        )

    assert run_db(flagged)["break_glass"] is True


def test_idp_outage_fails_closed(make_setup: Callable[..., Setup]) -> None:
    s = make_setup()
    container = s.client.app.state.container  # type: ignore[attr-defined]
    container.integrations_http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(503))
    )
    container._oidc = None
    start = s.client.get("/v1/admin/auth/oidc/start", follow_redirects=False)
    assert error_from(start) == "idp_unavailable"


def test_next_paths_cannot_leave_the_dashboard() -> None:
    assert safe_next("/approvals?x=1") == "/approvals?x=1"
    for bad in (
        "https://evil.test",
        "//evil.test",
        "/\\evil.test",
        "javascript:alert(1)",
        "",
        None,
    ):
        assert safe_next(bad) == "/"


def test_half_configured_sso_is_refused() -> None:
    with pytest.raises(ValueError, match="SSO needs"):
        settings_for_test(oidc_issuer=ISSUER)
    with pytest.raises(ValueError, match="ROLE_MAP"):
        sso_settings(oidc_group_claim="groups", oidc_group_role_map={"g": "owner"})
