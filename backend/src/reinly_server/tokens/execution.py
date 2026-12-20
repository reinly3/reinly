"""Signed, single-use execution tokens (ADR-0005 layer 3).

The control plane signs; the gateway verifies with the **public** key set only, so a
compromised gateway can't mint tokens. Compact JWS, ``alg: EdDSA`` (Ed25519) only.

Claims: ``iss`` reinly-control-plane, ``aud`` reinly-gateway, ``jti`` (128 random bits),
``sub`` agent, ``tid`` tenant, ``act`` action, ``ah`` action hash, ``dec`` decision,
``apr``/``apn`` approval id and nonce (base64url) when there is an approval, ``iat``,
``exp`` (60 s). ``kid`` in the header selects the key, for rotation.

:func:`verify_execution_token` fails closed: anything unexpected raises
:class:`TokenRejected` with a short reason for the log.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from reinly_server.core.security import derive_key

ISSUER = "reinly-control-plane"
AUDIENCE = "reinly-gateway"
CONTROL_AUDIENCE = "reinly-gateway-control"  # cancel requests (kill switch, 11.8)
ALGORITHM = "EdDSA"
TTL_S = 60
LEEWAY_S = 5
REQUIRED = ("iss", "aud", "jti", "sub", "tid", "act", "ah", "dec", "iat", "exp")


class TokenRejected(Exception):  # noqa: N818 - reads better at call sites
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ExecutionClaims:
    jti: str
    agent_id: str
    tenant_id: str
    action_id: str
    action_hash: str
    decision_id: str
    approval_id: str | None
    approval_nonce: bytes | None
    issued_at: int
    expires_at: int


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def key_id(public_key: Ed25519PublicKey) -> str:
    raw = public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()[:16]


class ExecutionTokenSigner:
    """Held by the control plane only. The key is derived from REINLY_SECRET_KEY."""

    def __init__(self, master_secret: str) -> None:
        seed = derive_key(master_secret, "execution-token-ed25519")
        self._private_key = Ed25519PrivateKey.from_private_bytes(seed)
        self.public_key = self._private_key.public_key()
        self.key_id = key_id(self.public_key)

    def jwks(self) -> dict[str, Any]:
        raw = self.public_key.public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        return {
            "keys": [
                {"kty": "OKP", "crv": "Ed25519", "alg": ALGORITHM, "use": "sig",
                 "kid": self.key_id, "x": _b64(raw)}
            ]
        }  # fmt: skip

    def sign(
        self,
        *,
        agent_id: str,
        tenant_id: str,
        action_id: str,
        action_hash: str,
        decision_id: str,
        approval_id: str | None = None,
        approval_nonce: bytes | None = None,
        now: float | None = None,
        ttl_s: int = TTL_S,
    ) -> tuple[str, ExecutionClaims]:
        issued = int(time.time() if now is None else now)
        jti = _b64(secrets.token_bytes(16))
        claims: dict[str, Any] = {
            "iss": ISSUER, "aud": AUDIENCE, "jti": jti, "sub": agent_id, "tid": tenant_id,
            "act": action_id, "ah": action_hash, "dec": decision_id,
            "iat": issued, "exp": issued + ttl_s,
        }  # fmt: skip
        if approval_id is not None:
            if approval_nonce is None:
                raise ValueError("an approval needs its nonce")
            claims["apr"] = approval_id
            claims["apn"] = _b64(approval_nonce)
        token = jwt.encode(
            claims, self._private_key, algorithm=ALGORITHM, headers={"kid": self.key_id}
        )
        return token, _claims(claims)


def sign_control(
    signer: ExecutionTokenSigner, tenant_id: str, agent_ids: list[str] | None, ttl_s: int = 30
) -> str:
    """A short-lived signed cancel request: all of a tenant's executions, or some agents'."""
    issued = int(time.time())
    claims: dict[str, Any] = {
        "iss": ISSUER, "aud": CONTROL_AUDIENCE, "jti": _b64(secrets.token_bytes(16)),
        "tid": tenant_id, "agents": agent_ids, "iat": issued, "exp": issued + ttl_s,
    }  # fmt: skip
    return jwt.encode(
        claims, signer._private_key, algorithm=ALGORITHM, headers={"kid": signer.key_id}
    )


def verify_control_token(
    token: str, keys: dict[str, Ed25519PublicKey]
) -> tuple[str, list[str] | None]:
    """(tenant id, agent ids or None for all). Raises TokenRejected."""
    try:
        header = jwt.get_unverified_header(token)
        key = keys.get(str(header.get("kid")))
        if header.get("alg") != ALGORITHM or key is None:
            raise TokenRejected("unknown key or algorithm")
        raw = jwt.decode(
            token, key, algorithms=[ALGORITHM], audience=CONTROL_AUDIENCE, issuer=ISSUER,
            leeway=LEEWAY_S, options={"require": ["iss", "aud", "tid", "iat", "exp"]},
        )  # fmt: skip
    except jwt.PyJWTError as error:
        raise TokenRejected(f"invalid control token: {type(error).__name__}") from error
    agents = raw.get("agents")
    if agents is not None and not (
        isinstance(agents, list) and all(isinstance(a, str) for a in agents)
    ):
        raise TokenRejected("malformed control token")
    return str(raw["tid"]), agents


def public_keys_from_jwks(jwks: dict[str, Any] | str) -> dict[str, Ed25519PublicKey]:
    """kid -> key. Only Ed25519 OKP keys are accepted; anything else is ignored."""
    data = json.loads(jwks) if isinstance(jwks, str) else jwks
    keys: dict[str, Ed25519PublicKey] = {}
    for item in data.get("keys", []):
        if item.get("kty") == "OKP" and item.get("crv") == "Ed25519" and "x" in item:
            raw = _unb64(str(item["x"]))
            if len(raw) == 32:
                key = Ed25519PublicKey.from_public_bytes(raw)
                keys[str(item.get("kid") or key_id(key))] = key
    return keys


def _claims(raw: dict[str, Any]) -> ExecutionClaims:
    nonce = raw.get("apn")
    return ExecutionClaims(
        jti=str(raw["jti"]),
        agent_id=str(raw["sub"]),
        tenant_id=str(raw["tid"]),
        action_id=str(raw["act"]),
        action_hash=str(raw["ah"]),
        decision_id=str(raw["dec"]),
        approval_id=str(raw["apr"]) if raw.get("apr") is not None else None,
        approval_nonce=_unb64(str(nonce)) if nonce is not None else None,
        issued_at=int(raw["iat"]),
        expires_at=int(raw["exp"]),
    )


def verify_execution_token(
    token: str, keys: dict[str, Ed25519PublicKey], *, now: float | None = None
) -> ExecutionClaims:
    """Verify signature, algorithm, issuer, audience and expiry. Raises TokenRejected."""
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as error:
        raise TokenRejected("malformed token") from error
    if header.get("alg") != ALGORITHM:
        raise TokenRejected("algorithm not allowed")
    key = keys.get(str(header.get("kid")))
    if key is None:
        raise TokenRejected("unknown signing key")
    try:
        raw = jwt.decode(
            token,
            key,
            algorithms=[ALGORITHM],
            audience=AUDIENCE,
            issuer=ISSUER,
            leeway=LEEWAY_S,
            options={"require": list(REQUIRED), "verify_iat": False, "verify_exp": False},
        )
    except jwt.PyJWTError as error:
        raise TokenRejected(f"invalid token: {type(error).__name__}") from error
    current = time.time() if now is None else now
    try:
        claims = _claims(raw)
    except (KeyError, ValueError, TypeError) as error:
        raise TokenRejected("malformed claims") from error
    if claims.expires_at + LEEWAY_S < current:
        raise TokenRejected("token expired")
    if claims.issued_at - LEEWAY_S > current or claims.expires_at - claims.issued_at > 600:
        raise TokenRejected("token times are implausible")
    if (claims.approval_id is None) != (claims.approval_nonce is None):
        raise TokenRejected("approval claims incomplete")
    return claims
