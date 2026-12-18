"""Security primitives for authentication (tasks 4.1.4, 4.2.2, 4.2.3, 4.2.4).

* **Agent API keys** (``rk_live_`` + 43 base64url characters = 256 random bits) are stored
  as HMAC-SHA-256 with a server-side pepper. Keys are long and random, so a slow hash adds
  nothing (database design, ``agent_credentials.key_hash``); the pepper means a stolen
  table alone is not enough to check guesses.
* **Admin passwords** are hashed with argon2id (NFR-14). Hashing runs in a worker thread so
  it doesn't block the event loop.
* **Tokens** are JWTs signed with Ed25519 (``EdDSA``). Agent tokens and admin access tokens
  have different audiences, so one can never be used as the other.

The pepper and the signing key are derived from ``REINLY_SECRET_KEY`` with HKDF, each with
its own label. One secret to manage; rotating it invalidates every API key and token.

Everything here fails closed: malformed input, bad signatures, wrong audience, expiry and
any unexpected error all end in :class:`AuthError`.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
import secrets
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Final, Literal

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError, VerificationError
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from reinly_server.core.errors import ErrorCode, ReinlyError, ValidationFailedError

API_KEY_PREFIX = "rk_live_"
API_KEY_RANDOM_BYTES = 32
API_KEY_DISPLAY_LENGTH = 12  # "rk_live_" + 4 characters, stored as key_prefix
_API_KEY_RE = re.compile(r"^rk_live_[A-Za-z0-9_-]{43}$")

TOKEN_ISSUER = "reinly"  # noqa: S105 - JWT issuer name, not a secret
AGENT_AUDIENCE: Final = "reinly-agent-api"
ADMIN_AUDIENCE: Final = "reinly-admin-api"
TOKEN_ALGORITHM = "EdDSA"  # noqa: S105 - algorithm name
TOKEN_LEEWAY_S = 5  # 04-failure-modes.md: clock skew

REFRESH_TOKEN_BYTES = 32
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 1024

_HKDF_SALT = b"reinly-key-derivation-v1"


class AuthError(ReinlyError):
    """401: missing, malformed, unknown, revoked or expired credentials."""

    code = ErrorCode.AUTH_INVALID_CREDENTIALS

    def __init__(self, detail: str = "invalid credentials", *, reason: str = "invalid") -> None:
        super().__init__(detail, headers={"WWW-Authenticate": "Bearer"})
        self.reason = reason


class TokenExpiredError(AuthError):
    code = ErrorCode.AUTH_TOKEN_EXPIRED

    def __init__(self) -> None:
        super().__init__("token expired", reason="expired")


def derive_key(secret: str, label: str, length: int = 32) -> bytes:
    """HKDF-SHA-256 sub-key of the master secret, separated by ``label``."""
    hkdf = HKDF(algorithm=hashes.SHA256(), length=length, salt=_HKDF_SALT, info=label.encode())
    return hkdf.derive(secret.encode("utf-8"))


# ---------------------------------------------------------------- API keys


@dataclass(frozen=True)
class NewApiKey:
    secret: str  # shown to the admin exactly once, never stored
    prefix: str
    digest: bytes


class ApiKeyHasher:
    def __init__(self, master_secret: str) -> None:
        self._pepper = derive_key(master_secret, "agent-api-key-pepper")

    def digest(self, api_key: str) -> bytes:
        return hmac.new(self._pepper, api_key.encode("utf-8"), hashlib.sha256).digest()

    def generate(self) -> NewApiKey:
        secret = API_KEY_PREFIX + secrets.token_urlsafe(API_KEY_RANDOM_BYTES)
        return NewApiKey(
            secret=secret, prefix=secret[:API_KEY_DISPLAY_LENGTH], digest=self.digest(secret)
        )

    def matches(self, api_key: str, stored_digest: bytes) -> bool:
        return hmac.compare_digest(self.digest(api_key), stored_digest)


def parse_api_key(value: str) -> tuple[str, str]:
    """Return ``(key, prefix)`` for a well-formed key; raise :class:`AuthError` otherwise."""
    if not _API_KEY_RE.match(value):
        raise AuthError(reason="malformed_key")
    return value, value[:API_KEY_DISPLAY_LENGTH]


# ---------------------------------------------------------------- passwords

_password_hasher = PasswordHasher()  # argon2id with the library's current recommended cost


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    """Verified against when the e-mail is unknown, so both paths take about the same time."""
    return _password_hasher.hash(secrets.token_urlsafe(16))


def validate_new_password(password: str) -> None:
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise ValidationFailedError(
            f"password must be {MIN_PASSWORD_LENGTH}-{MAX_PASSWORD_LENGTH} characters"
        )


def hash_password_sync(password: str, *, validate: bool = True) -> str:
    """argon2id hash. ``validate`` checks the length rules for *new* passwords."""
    if validate:
        validate_new_password(password)
    return _password_hasher.hash(password)


async def hash_password(password: str, *, validate: bool = True) -> str:
    return await asyncio.to_thread(hash_password_sync, password, validate=validate)


def _verify_password_sync(stored_hash: str | None, password: str) -> bool:
    try:
        return _password_hasher.verify(stored_hash or _dummy_hash(), password) and bool(stored_hash)
    except (VerificationError, InvalidHashError, Argon2Error):
        return False


async def verify_password(stored_hash: str | None, password: str) -> bool:
    """Constant-ish time check. ``stored_hash=None`` (unknown user, SSO-only) is always False."""
    return await asyncio.to_thread(_verify_password_sync, stored_hash, password)


def password_needs_rehash(stored_hash: str) -> bool:
    try:
        return _password_hasher.check_needs_rehash(stored_hash)
    except (InvalidHashError, Argon2Error):
        return True


# ---------------------------------------------------------------- refresh tokens


def new_refresh_token() -> tuple[str, bytes]:
    """A random refresh token and the SHA-256 digest stored in ``user_sessions``."""
    token = secrets.token_urlsafe(REFRESH_TOKEN_BYTES)
    return token, refresh_token_digest(token)


def refresh_token_digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


# ---------------------------------------------------------------- JWTs

Audience = Literal["reinly-agent-api", "reinly-admin-api"]


@dataclass(frozen=True)
class TokenClaims:
    subject: str
    tenant_id: str
    audience: str
    issued_at: int
    expires_at: int
    token_id: str
    extra: dict[str, Any]


class TokenSigner:
    """Signs and verifies agent tokens and admin access tokens."""

    def __init__(self, master_secret: str) -> None:
        seed = derive_key(master_secret, "auth-token-signing-ed25519")
        self._private_key = Ed25519PrivateKey.from_private_bytes(seed)
        self._public_key = self._private_key.public_key()
        raw = self._public_key.public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.key_id = hashlib.sha256(raw).hexdigest()[:16]

    def sign(
        self,
        *,
        subject: str,
        tenant_id: str,
        audience: Audience,
        ttl_s: int,
        extra: dict[str, Any] | None = None,
        now: float | None = None,
    ) -> tuple[str, int]:
        issued = int(time.time() if now is None else now)
        claims: dict[str, Any] = {
            **(extra or {}),
            "iss": TOKEN_ISSUER,
            "aud": audience,
            "sub": subject,
            "ten": tenant_id,
            "iat": issued,
            "exp": issued + ttl_s,
            "jti": secrets.token_urlsafe(16),
        }
        token = jwt.encode(
            claims, self._private_key, algorithm=TOKEN_ALGORITHM, headers={"kid": self.key_id}
        )
        return token, issued + ttl_s

    def verify(self, token: str, *, audience: Audience) -> TokenClaims:
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != TOKEN_ALGORITHM or header.get("kid") != self.key_id:
                raise AuthError(reason="bad_token")
            payload: dict[str, Any] = jwt.decode(
                token,
                self._public_key,
                algorithms=[TOKEN_ALGORITHM],
                audience=audience,
                issuer=TOKEN_ISSUER,
                leeway=TOKEN_LEEWAY_S,
                options={"require": ["exp", "iat", "sub", "aud", "iss", "jti"]},
            )
        except AuthError:
            raise
        except jwt.ExpiredSignatureError as exc:
            raise TokenExpiredError() from exc
        except Exception as exc:  # any other decode problem: deny
            raise AuthError(reason="bad_token") from exc
        tenant_id = payload.get("ten")
        if not isinstance(tenant_id, str) or not isinstance(payload["sub"], str):
            raise AuthError(reason="bad_token")
        known = {"iss", "aud", "sub", "ten", "iat", "exp", "jti"}
        return TokenClaims(
            subject=payload["sub"],
            tenant_id=tenant_id,
            audience=audience,
            issued_at=int(payload["iat"]),
            expires_at=int(payload["exp"]),
            token_id=str(payload["jti"]),
            extra={k: v for k, v in payload.items() if k not in known},
        )


def bearer_token(authorization: str | None) -> str:
    """Extract the token from ``Authorization: Bearer <token>``; raise if missing."""
    if not authorization:
        raise AuthError("missing bearer token", reason="missing")
    scheme, _, value = authorization.partition(" ")
    value = value.strip()
    if scheme.lower() != "bearer" or not value or len(value) > 4096:
        raise AuthError(reason="malformed")
    return value


class Security:
    """The API key hasher and token signer for one settings object (held by the container)."""

    def __init__(self, master_secret: str) -> None:
        self.api_keys = ApiKeyHasher(master_secret)
        self.tokens = TokenSigner(master_secret)
