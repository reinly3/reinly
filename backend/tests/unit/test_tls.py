"""TLS everywhere and the mutual TLS option (task 18.6)."""

from __future__ import annotations

import datetime as dt
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from reinly_gateway.config import GatewaySettings
from reinly_server.core.config import Settings
from reinly_server.core.tls import (
    TlsConfigError,
    client_ssl_context,
    database_url_uses_tls,
    redis_url_uses_tls,
    uvicorn_tls_options,
)

SECRET = "fake-" + "s" * 60
PROD_DB = "postgresql+asyncpg://reinly:pw-from-secret-store@db.internal/reinly"


# ------------------------------------------------------------------ certificates for tests


@dataclass
class Pki:
    ca: Path
    server_cert: Path
    server_key: Path
    client_cert: Path
    client_key: Path
    other_cert: Path  # issued by a different CA
    other_key: Path


def _key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def _write_key(path: Path, key: ec.EllipticCurvePrivateKey) -> Path:
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return path


def _cert(
    subject: str,
    key: ec.EllipticCurvePrivateKey,
    issuer: tuple[x509.Name, ec.EllipticCurvePrivateKey] | None,
    *,
    ca: bool = False,
    server: bool = False,
) -> x509.Certificate:
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)])
    issuer_name, issuer_key = issuer if issuer else (name, key)
    now = dt.datetime.now(dt.UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(issuer_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
            critical=False,
        )
    )
    if ca:
        builder = builder.add_extension(
            x509.KeyUsage(
                digital_signature=True, key_cert_sign=True, crl_sign=True,
                content_commitment=False, key_encipherment=False, data_encipherment=False,
                key_agreement=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )  # fmt: skip
    if server:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False
        ).add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    elif not ca:
        builder = builder.add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False
        )
    return builder.sign(issuer_key, hashes.SHA256())


@pytest.fixture(scope="module")
def pki(tmp_path_factory: pytest.TempPathFactory) -> Pki:
    d = tmp_path_factory.mktemp("pki")
    ca_key, other_ca_key = _key(), _key()
    ca = _cert("Reinly test CA", ca_key, None, ca=True)
    other_ca = _cert("Somebody else's CA", other_ca_key, None, ca=True)
    paths = {}
    for name, subject, issuer, server in (
        ("server", "localhost", (ca.subject, ca_key), True),
        ("client", "agent-1", (ca.subject, ca_key), False),
        ("other", "agent-2", (other_ca.subject, other_ca_key), False),
    ):
        key = _key()
        cert = _cert(subject, key, issuer, server=server)
        (d / f"{name}.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        paths[name] = (d / f"{name}.pem", _write_key(d / f"{name}.key", key))
    (d / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    return Pki(d / "ca.pem", *paths["server"], *paths["client"], *paths["other"])


# ------------------------------------------------------------------ settings checks


def prod(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "env": "production",
        "secret_key": SECRET,
        "database_url": PROD_DB + "?ssl=require",
        "redis_url": "rediss://redis.internal:6380/0",
        "tls_terminated_by_proxy": True,
        **overrides,
    }
    return Settings(**values)


def test_production_with_tls_everywhere_loads() -> None:
    settings = prod()
    assert settings.internal_tls == "required"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"tls_terminated_by_proxy": False}, "serve TLS"),
        ({"database_url": PROD_DB}, "DATABASE_URL must use TLS"),
        ({"database_url": PROD_DB + "?ssl=disable"}, "DATABASE_URL must use TLS"),
        ({"redis_url": "redis://redis.internal:6379/0"}, "REDIS_URL must use rediss"),
        ({"gateway_url": "http://gateway.internal:8100"}, "GATEWAY_URL must use https"),
    ],
)
def test_production_refuses_plaintext_links(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        prod(**overrides)


def test_a_private_network_must_be_stated_explicitly() -> None:
    settings = prod(
        internal_tls="not_required",
        database_url=PROD_DB,
        redis_url="redis://redis:6379/0",
        gateway_url="http://gateway:8100",
    )
    assert settings.internal_tls == "not_required"


def test_staging_and_dev_are_checked_like_production() -> None:
    for env in ("dev", "staging"):
        with pytest.raises(ValueError, match="serve TLS"):
            prod(env=env, tls_terminated_by_proxy=False)


def test_local_needs_no_tls() -> None:
    assert Settings(env="local").tls_cert_file is None


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"tls_cert_file": "/x/cert.pem"}, "go together"),
        ({"tls_client_auth": "required"}, "needs the server to serve TLS"),
        (
            {"tls_cert_file": "/c", "tls_key_file": "/k", "tls_client_auth": "required"},
            "needs REINLY_TLS_CLIENT_CA_FILE",
        ),
        ({"gateway_client_cert_file": "/c"}, "go together"),
    ],
)
def test_half_configured_tls_is_refused_everywhere(values: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Settings(env="local", **values)


def test_gateway_settings_are_checked_too() -> None:
    with pytest.raises(ValueError, match="serve TLS"):
        GatewaySettings(env="production", database_url=PROD_DB + "?ssl=require")
    with pytest.raises(ValueError, match="DATABASE_URL must use TLS"):
        GatewaySettings(env="production", database_url=PROD_DB, tls_terminated_by_proxy=True)
    with pytest.raises(ValueError, match="needs REINLY_GATEWAY_TLS_CLIENT_CA_FILE"):
        GatewaySettings(tls_cert_file="/c", tls_key_file="/k", tls_client_auth="required")
    ok = GatewaySettings(
        env="production", database_url=PROD_DB + "?sslmode=verify-full",
        tls_terminated_by_proxy=True,
    )  # fmt: skip
    assert ok.internal_tls == "required"


def test_the_internal_gateway_follows_internal_tls() -> None:
    """Only the API reaches the gateway, so on a stated private network it may listen in
    plain HTTP; with internal TLS required it must serve TLS (or sit behind a proxy)."""
    private = GatewaySettings(env="production", database_url=PROD_DB, internal_tls="not_required")
    assert private.tls_cert_file is None
    with pytest.raises(ValueError, match="serve TLS"):
        GatewaySettings(env="production", database_url=PROD_DB + "?ssl=require")
    with pytest.raises(ValueError, match="serve TLS"):
        prod(tls_terminated_by_proxy=False, internal_tls="not_required",
             database_url=PROD_DB, redis_url="redis://r:6379/0")  # fmt: skip


def test_url_checks() -> None:
    assert database_url_uses_tls(PROD_DB + "?ssl=require")
    assert database_url_uses_tls(PROD_DB + "?sslmode=verify-ca")
    assert database_url_uses_tls("postgresql+asyncpg://u@/db?host=/var/run/postgresql")
    assert not database_url_uses_tls(PROD_DB + "?sslmode=prefer")
    assert redis_url_uses_tls("rediss://r:6380/0")
    assert redis_url_uses_tls("unix:///var/run/redis.sock")
    assert not redis_url_uses_tls("redis://r:6379/0")


def test_missing_tls_files_fail_at_start(tmp_path: Path) -> None:
    with pytest.raises(TlsConfigError, match="not found"):
        uvicorn_tls_options(str(tmp_path / "nope.pem"), str(tmp_path / "nope.key"), None, "off")
    assert uvicorn_tls_options(None, None, None, "off") == {}


# ------------------------------------------------------------------ a real handshake


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _ok_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    if scope["type"] != "http":
        return
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


@pytest.fixture
def mtls_server(pki: Pki) -> Iterator[str]:
    port = _free_port()
    options = uvicorn_tls_options(
        str(pki.server_cert), str(pki.server_key), str(pki.ca), "required"
    )
    config = uvicorn.Config(_ok_app, host="127.0.0.1", port=port, log_level="error", **options)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started
    try:
        yield f"https://localhost:{port}/"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def _get(url: str, context: ssl.SSLContext) -> int:
    with urllib.request.urlopen(url, context=context, timeout=5) as response:  # noqa: S310
        return int(response.status)


def test_mutual_tls_admits_only_clients_with_a_certificate_from_the_ca(
    pki: Pki, mtls_server: str
) -> None:
    good = client_ssl_context(str(pki.ca), str(pki.client_cert), str(pki.client_key))
    assert good is not None
    assert _get(mtls_server, good) == 200

    no_cert = client_ssl_context(str(pki.ca))
    assert no_cert is not None
    with pytest.raises((ssl.SSLError, urllib.error.URLError, ConnectionError)):
        _get(mtls_server, no_cert)

    wrong_ca = client_ssl_context(str(pki.ca), str(pki.other_cert), str(pki.other_key))
    assert wrong_ca is not None
    with pytest.raises((ssl.SSLError, urllib.error.URLError, ConnectionError)):
        _get(mtls_server, wrong_ca)


def test_clients_refuse_a_server_their_ca_did_not_sign(pki: Pki, mtls_server: str) -> None:
    system_trust = ssl.create_default_context()
    system_trust.load_cert_chain(pki.client_cert, pki.client_key)
    with pytest.raises((ssl.SSLError, urllib.error.URLError)):
        _get(mtls_server, system_trust)


def test_a_client_certificate_needs_its_key(pki: Pki) -> None:
    with pytest.raises(TlsConfigError, match="key file"):
        client_ssl_context(str(pki.ca), str(pki.client_cert))
