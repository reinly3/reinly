"""The SDK over TLS and mutual TLS (task 18.6).

Certificates are made with the ``openssl`` command (the SDK itself needs nothing beyond
the standard library), in a throwaway directory.
"""

from __future__ import annotations

import shutil
import ssl
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from reinly import Reinly
from reinly.config import ReinlyConfig
from reinly.errors import ConfigurationError, GovernanceUnavailable
from reinly.testing import MockReinlyServer

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")


@dataclass
class Pki:
    ca: Path
    server: tuple[Path, Path]
    client: tuple[Path, Path]
    stranger: tuple[Path, Path]  # signed by another CA


def _run(*args: str, cwd: Path) -> None:
    openssl = shutil.which("openssl") or "openssl"
    subprocess.run([openssl, *args], cwd=cwd, check=True, capture_output=True)  # noqa: S603


def _ca(d: Path, name: str) -> None:
    _run("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
         "-keyout", f"{name}.key", "-out", f"{name}.pem", "-days", "1", "-subj", f"/CN={name}",
         "-addext", "basicConstraints=critical,CA:TRUE",
         "-addext", "keyUsage=critical,keyCertSign,cRLSign", cwd=d)  # fmt: skip


def _leaf(d: Path, name: str, ca: str, usage: str, san: str | None) -> tuple[Path, Path]:
    ext = d / f"{name}.ext"
    lines = [
        "basicConstraints=CA:FALSE",
        f"extendedKeyUsage={usage}",
        "subjectKeyIdentifier=hash",
        "authorityKeyIdentifier=keyid",
    ]
    if san:
        lines.append(f"subjectAltName={san}")
    ext.write_text("\n".join(lines) + "\n")
    _run("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
         "-keyout", f"{name}.key", "-out", f"{name}.csr", "-subj", f"/CN={name}",
         cwd=d)  # fmt: skip
    _run("x509", "-req", "-in", f"{name}.csr", "-CA", f"{ca}.pem", "-CAkey", f"{ca}.key",
         "-CAcreateserial", "-out", f"{name}.pem", "-days", "1", "-extfile", ext.name,
         cwd=d)  # fmt: skip
    return d / f"{name}.pem", d / f"{name}.key"


@pytest.fixture(scope="module")
def pki(tmp_path_factory: pytest.TempPathFactory) -> Pki:
    d = tmp_path_factory.mktemp("pki")
    _ca(d, "ca")
    _ca(d, "other-ca")
    return Pki(
        ca=d / "ca.pem",
        server=_leaf(d, "server", "ca", "serverAuth", "DNS:localhost"),
        client=_leaf(d, "agent", "ca", "clientAuth", None),
        stranger=_leaf(d, "stranger", "other-ca", "clientAuth", None),
    )


@pytest.fixture
def mtls_server(pki: Pki) -> Iterator[MockReinlyServer]:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*pki.server)
    context.load_verify_locations(pki.ca)
    context.verify_mode = ssl.CERT_REQUIRED
    with MockReinlyServer(tls=context) as server:
        yield server


def make(server: MockReinlyServer, **tls: object) -> Reinly:
    return Reinly(
        base_url=server.url, api_key=server.api_key, environment="production", max_retries=0,
        **tls,
    )  # fmt: skip


def test_mutual_tls_with_a_certificate_from_the_ca(pki: Pki, mtls_server: MockReinlyServer) -> None:
    client = make(
        mtls_server, ca_file=str(pki.ca), client_cert_file=str(pki.client[0]),
        client_key_file=str(pki.client[1]),
    )  # fmt: skip
    assert client.me()["agent_id"] == mtls_server.agent_id


@pytest.mark.parametrize("who", ["no certificate", "another CA's certificate"])
def test_the_server_refuses_other_clients_and_the_sdk_fails_closed(
    pki: Pki, mtls_server: MockReinlyServer, who: str
) -> None:
    tls: dict[str, object] = {"ca_file": str(pki.ca)}
    if who != "no certificate":
        tls.update(client_cert_file=str(pki.stranger[0]), client_key_file=str(pki.stranger[1]))
    with pytest.raises(GovernanceUnavailable):
        make(mtls_server, **tls).me()


def test_the_sdk_refuses_a_server_its_ca_did_not_sign(
    pki: Pki, mtls_server: MockReinlyServer
) -> None:
    cert, key = pki.client
    client = make(mtls_server, client_cert_file=str(cert), client_key_file=str(key))
    with pytest.raises(GovernanceUnavailable):
        client.me()


def test_tls_files_are_checked_when_the_client_is_made(tmp_path: Path) -> None:
    base = {"base_url": "https://reinly.example.com", "api_key": "rk_test_" + "x" * 43}
    with pytest.raises(ConfigurationError, match="go together"):
        ReinlyConfig(**base, client_cert_file=str(tmp_path / "a.pem"))
    with pytest.raises(ConfigurationError, match="not found"):
        ReinlyConfig(**base, ca_file=str(tmp_path / "missing.pem"))


def test_tls_files_come_from_the_environment(pki: Pki, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REINLY_BASE_URL", "https://reinly.example.com")
    monkeypatch.setenv("REINLY_API_KEY", "rk_test_" + "x" * 43)
    monkeypatch.setenv("REINLY_CA_FILE", str(pki.ca))
    monkeypatch.setenv("REINLY_CLIENT_CERT_FILE", str(pki.client[0]))
    monkeypatch.setenv("REINLY_CLIENT_KEY_FILE", str(pki.client[1]))
    config = ReinlyConfig.from_env()
    assert config.ca_file == str(pki.ca)
    assert config.ssl_context() is not None
    assert "client_key_file" not in repr(config)
