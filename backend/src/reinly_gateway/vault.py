"""Credential vault (10.3.1, ADR-0005 layer 1): agents never hold real credentials.

Envelope encryption: each credential has its own random data key (DEK); the secret is
encrypted with AES-256-GCM under the DEK, and the DEK is encrypted with AES-256-GCM under
the key-encryption key (KEK) from the deployment's secret store. The tenant, kind and name
are authenticated as associated data, so a ciphertext can't be moved to another credential.

Secrets never leave the gateway: executors inject them, and :func:`scrub` removes known
secret values from anything returned (output, errors).

CLI (run on the gateway host; the secret is read from stdin, never from arguments)::

    printf '%s' "$SECRET" | python -m reinly_gateway.vault put --tenant ten_... \\
        --kind database --name app_db
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import os
import sys
from collections.abc import Iterable
from datetime import UTC, datetime

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_gateway.models import Credential
from reinly_server.core.ids import new_id

NONCE_BYTES = 12
REDACTED = "[REDACTED]"


class VaultError(Exception):
    """No usable credential (missing, wrong key, tampered). Executors refuse to run."""


def _kek_bytes(kek_b64: str) -> bytes:
    try:
        key = base64.b64decode(kek_b64, validate=True)
    except (ValueError, TypeError) as error:
        raise VaultError("the KEK is not valid base64") from error
    if len(key) != 32:
        raise VaultError("the KEK must be 32 bytes")
    return key


def _aad(tenant_id: str, kind: str, name: str) -> bytes:
    return f"reinly-credential|{tenant_id}|{kind}|{name}".encode()


def seal(kek_b64: str, tenant_id: str, kind: str, name: str, secret: str) -> tuple[bytes, bytes]:
    """Return (ciphertext, wrapped DEK), each prefixed with its nonce."""
    aad = _aad(tenant_id, kind, name)
    dek = AESGCM.generate_key(bit_length=256)
    nonce = os.urandom(NONCE_BYTES)
    ciphertext = nonce + AESGCM(dek).encrypt(nonce, secret.encode("utf-8"), aad)
    wrap_nonce = os.urandom(NONCE_BYTES)
    wrapped = wrap_nonce + AESGCM(_kek_bytes(kek_b64)).encrypt(wrap_nonce, dek, aad)
    return ciphertext, wrapped


def unseal(
    kek_b64: str, tenant_id: str, kind: str, name: str, ciphertext: bytes, wrapped: bytes
) -> str:
    aad = _aad(tenant_id, kind, name)
    try:
        dek = AESGCM(_kek_bytes(kek_b64)).decrypt(wrapped[:NONCE_BYTES], wrapped[NONCE_BYTES:], aad)
        plain = AESGCM(dek).decrypt(ciphertext[:NONCE_BYTES], ciphertext[NONCE_BYTES:], aad)
    except VaultError:
        raise
    except Exception as error:  # InvalidTag, short input: tampered or wrong key
        raise VaultError("credential can't be decrypted") from error
    return plain.decode("utf-8")


class Vault:
    def __init__(self, session: AsyncSession, kek_b64: str | None, kek_id: str) -> None:
        self.session = session
        self.kek_b64 = kek_b64
        self.kek_id = kek_id

    async def get(self, tenant_id: str, kind: str, name: str) -> str:
        if not self.kek_b64:
            raise VaultError("no key-encryption key is configured")
        row = await self.session.scalar(
            select(Credential).where(
                Credential.tenant_id == tenant_id,
                Credential.target_kind == kind,
                Credential.target_name == name,
            )
        )
        if row is None:
            raise VaultError(f"no credential for {kind} {name!r}")
        return unseal(self.kek_b64, tenant_id, kind, name, row.ciphertext, row.dek_wrapped)

    async def put(self, tenant_id: str, kind: str, name: str, secret: str) -> str:
        if not self.kek_b64:
            raise VaultError("no key-encryption key is configured")
        ciphertext, wrapped = seal(self.kek_b64, tenant_id, kind, name, secret)
        row = await self.session.scalar(
            select(Credential)
            .where(
                Credential.tenant_id == tenant_id,
                Credential.target_kind == kind,
                Credential.target_name == name,
            )
            .with_for_update()
        )
        if row is None:
            row = Credential(
                id=new_id("crd"), tenant_id=tenant_id, target_kind=kind, target_name=name,
                ciphertext=ciphertext, dek_wrapped=wrapped, kek_id=self.kek_id,
                created_at=datetime.now(UTC),
            )  # fmt: skip
            self.session.add(row)
        else:
            row.ciphertext, row.dek_wrapped, row.kek_id = ciphertext, wrapped, self.kek_id
            row.rotated_at = datetime.now(UTC)
        await self.session.flush()
        return row.id


def scrub(text: str, secrets: Iterable[str]) -> str:
    """Replace every known secret value (and its common encodings) with [REDACTED]."""
    for secret in secrets:
        if not secret or len(secret) < 4:
            continue
        for form in {secret, base64.b64encode(secret.encode()).decode()}:
            text = text.replace(form, REDACTED)
    return text


def _main(argv: list[str] | None = None) -> int:  # pragma: no cover - thin CLI
    from sqlalchemy.ext.asyncio import create_async_engine

    from reinly_gateway.config import get_gateway_settings
    from reinly_server.core.db import create_session_factory

    parser = argparse.ArgumentParser(prog="python -m reinly_gateway.vault")
    sub = parser.add_subparsers(dest="command", required=True)
    put = sub.add_parser("put", help="store or rotate a credential (secret on stdin)")
    put.add_argument("--tenant", required=True)
    put.add_argument("--kind", required=True, choices=["database", "http", "git", "file"])
    put.add_argument("--name", required=True)
    args = parser.parse_args(argv)
    secret = sys.stdin.read().rstrip("\n")
    if not secret:
        print("no secret on stdin", file=sys.stderr)
        return 2
    settings = get_gateway_settings()

    async def run() -> str:
        engine = create_async_engine(settings.database_url.get_secret_value())
        try:
            async with create_session_factory(engine)() as session, session.begin():
                kek = settings.kek.get_secret_value() if settings.kek else None
                return await Vault(session, kek, settings.kek_id).put(
                    args.tenant, args.kind, args.name, secret
                )
        finally:
            await engine.dispose()

    print(asyncio.run(run()))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
