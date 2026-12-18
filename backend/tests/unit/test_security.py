"""API keys, passwords and tokens (core.security). All failures must end in a refusal."""

from __future__ import annotations

import base64
import json
import time

import jwt
import pytest

from reinly_server.core.errors import ErrorCode, ValidationFailedError
from reinly_server.core.security import (
    ADMIN_AUDIENCE,
    AGENT_AUDIENCE,
    API_KEY_PREFIX,
    ApiKeyHasher,
    Audience,
    AuthError,
    Security,
    TokenExpiredError,
    bearer_token,
    derive_key,
    hash_password,
    new_refresh_token,
    parse_api_key,
    password_needs_rehash,
    refresh_token_digest,
    verify_password,
)

SECRET = "unit-test-master-secret-" + "x" * 16


@pytest.fixture
def security() -> Security:
    return Security(SECRET)


def sign(security: Security, audience: Audience = AGENT_AUDIENCE, now: float | None = None) -> str:
    token, _ = security.tokens.sign(
        subject="agt_01JF0000000000000000000000",
        tenant_id="ten_01JF0000000000000000000000",
        audience=audience,
        ttl_s=900,
        extra={"cid": "key_01JF0000000000000000000000"},
        now=now,
    )
    return token


# ------------------------------------------------------------------ key derivation


def test_derived_keys_depend_on_label_and_secret() -> None:
    assert derive_key(SECRET, "a") != derive_key(SECRET, "b")
    assert derive_key(SECRET, "a") != derive_key(SECRET + "!", "a")
    assert derive_key(SECRET, "a") == derive_key(SECRET, "a")
    assert len(derive_key(SECRET, "a")) == 32


# ------------------------------------------------------------------ API keys


def test_generated_keys_have_the_documented_format() -> None:
    hasher = ApiKeyHasher(SECRET)
    key = hasher.generate()
    assert key.secret.startswith(API_KEY_PREFIX)
    assert len(key.secret) == len(API_KEY_PREFIX) + 43
    assert key.prefix == key.secret[:12]
    assert parse_api_key(key.secret) == (key.secret, key.prefix)
    assert hasher.matches(key.secret, key.digest)
    assert key.secret.encode() not in key.digest


def test_keys_are_unique_and_peppered() -> None:
    hasher = ApiKeyHasher(SECRET)
    keys = {hasher.generate().secret for _ in range(50)}
    assert len(keys) == 50
    key = hasher.generate()
    assert not ApiKeyHasher(SECRET + "-other").matches(key.secret, key.digest)
    assert not hasher.matches(key.secret[:-1] + ("A" if key.secret[-1] != "A" else "B"), key.digest)


@pytest.mark.parametrize(
    "value",
    ["", "rk_live_", "rk_live_short", "rk_test_" + "A" * 43, API_KEY_PREFIX + "A" * 42,
     API_KEY_PREFIX + "A" * 44, API_KEY_PREFIX + "A" * 42 + "!", " " + API_KEY_PREFIX + "A" * 43],
)  # fmt: skip
def test_malformed_keys_are_refused(value: str) -> None:
    with pytest.raises(AuthError) as caught:
        parse_api_key(value)
    assert caught.value.code is ErrorCode.AUTH_INVALID_CREDENTIALS


# ------------------------------------------------------------------ passwords


async def test_password_hash_and_verify() -> None:
    hashed = await hash_password("correct horse battery")
    assert hashed.startswith("$argon2id$")
    assert await verify_password(hashed, "correct horse battery")
    assert not await verify_password(hashed, "correct horse batterY")
    assert not await verify_password(None, "anything at all")
    assert not await verify_password("not-a-hash", "anything at all")
    assert not password_needs_rehash(hashed)
    assert password_needs_rehash("not-a-hash")


async def test_new_passwords_must_be_long_enough() -> None:
    with pytest.raises(ValidationFailedError):
        await hash_password("short")
    assert (await hash_password("short", validate=False)).startswith("$argon2id$")


def test_refresh_tokens_are_random_and_stored_as_digests() -> None:
    token, digest = new_refresh_token()
    other, _ = new_refresh_token()
    assert token != other
    assert digest == refresh_token_digest(token)
    assert len(digest) == 32


# ------------------------------------------------------------------ tokens


def test_token_round_trip(security: Security) -> None:
    claims = security.tokens.verify(sign(security), audience=AGENT_AUDIENCE)
    assert claims.subject == "agt_01JF0000000000000000000000"
    assert claims.tenant_id == "ten_01JF0000000000000000000000"
    assert claims.extra == {"cid": "key_01JF0000000000000000000000"}
    assert claims.expires_at - claims.issued_at == 900


def test_agent_and_admin_tokens_are_not_interchangeable(security: Security) -> None:
    with pytest.raises(AuthError):
        security.tokens.verify(sign(security, AGENT_AUDIENCE), audience=ADMIN_AUDIENCE)
    with pytest.raises(AuthError):
        security.tokens.verify(sign(security, ADMIN_AUDIENCE), audience=AGENT_AUDIENCE)


def test_token_from_another_secret_is_refused(security: Security) -> None:
    with pytest.raises(AuthError):
        Security(SECRET + "-other").tokens.verify(sign(security), audience=AGENT_AUDIENCE)


def test_expired_token_says_so(security: Security) -> None:
    old = sign(security, now=time.time() - 3600)
    with pytest.raises(TokenExpiredError) as caught:
        security.tokens.verify(old, audience=AGENT_AUDIENCE)
    assert caught.value.code is ErrorCode.AUTH_TOKEN_EXPIRED


def _b64(data: dict[str, object]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def test_tampered_and_unsigned_tokens_are_refused(security: Security) -> None:
    token = sign(security)
    header, payload, signature = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["sub"] = "agt_01JF0000000000000000000001"
    forged = f"{header}.{_b64(claims)}.{signature}"
    unsigned = jwt.encode(claims, key="", algorithm="none")
    hs256 = jwt.encode(claims, "guess-the-secret-value-at-least-32-bytes", algorithm="HS256")
    for bad in (forged, unsigned, hs256, token + "x", "", "a.b.c", token.replace(".", "", 1)):
        with pytest.raises(AuthError):
            security.tokens.verify(bad, audience=AGENT_AUDIENCE)


def test_tokens_must_carry_the_required_claims(security: Security) -> None:
    private_key = security.tokens._private_key  # test-only access to forge a signed token
    for missing in ("exp", "sub", "jti", "iss", "ten"):
        claims: dict[str, object] = {
            "iss": "reinly",
            "aud": AGENT_AUDIENCE,
            "sub": "agt_01JF0000000000000000000000",
            "ten": "ten_01JF0000000000000000000000",
            "iat": int(time.time()),
            "exp": int(time.time()) + 60,
            "jti": "j",
        }
        del claims[missing]
        token = jwt.encode(
            claims, private_key, algorithm="EdDSA", headers={"kid": security.tokens.key_id}
        )
        with pytest.raises(AuthError):
            security.tokens.verify(token, audience=AGENT_AUDIENCE)


@pytest.mark.parametrize(
    ("header", "expected"),
    [("Bearer abc", "abc"), ("bearer  abc ", "abc"), ("BEARER abc", "abc")],
)
def test_bearer_token_extraction(header: str, expected: str) -> None:
    assert bearer_token(header) == expected


@pytest.mark.parametrize(
    "header", [None, "", "Bearer", "Bearer ", "Basic abc", "abc", "Bearer " + "a" * 5000]
)
def test_bad_authorization_headers_are_refused(header: str | None) -> None:
    with pytest.raises(AuthError) as caught:
        bearer_token(header)
    assert caught.value.headers == {"WWW-Authenticate": "Bearer"}
