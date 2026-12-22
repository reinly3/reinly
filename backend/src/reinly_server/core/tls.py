"""TLS everywhere (task 18.6): serving, client certificates and transport checks.

Shared by the API (``python -m reinly_server``) and the gateway (``python -m
reinly_gateway``):

* :func:`uvicorn_tls_options` turns the ``tls_*`` settings into uvicorn's ``ssl_*``
  arguments. With ``tls_client_auth = "required"`` the TLS handshake itself refuses any
  client without a certificate issued by ``tls_client_ca_file`` (mutual TLS); nothing
  reaches the application without one.
* :func:`client_ssl_context` builds the context an internal client (the API calling the
  gateway) uses: a private CA to trust and, for mutual TLS, its own certificate.
* :func:`transport_problems` lists plaintext links in a non-local deployment. Settings
  refuse to load while any remain, unless the operator states that a proxy terminates
  TLS (``tls_terminated_by_proxy``) or that the internal network is private and trusted
  (``internal_tls = "not_required"``). Both are explicit, logged choices.
"""

from __future__ import annotations

import ssl
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

ClientAuth = Literal["off", "optional", "required"]
_CERT_REQS = {"off": ssl.CERT_NONE, "optional": ssl.CERT_OPTIONAL, "required": ssl.CERT_REQUIRED}
_DB_TLS_MODES = {"require", "verify-ca", "verify-full", "true"}


class TlsConfigError(ValueError):
    pass


def tls_setting_problems(
    prefix: str,
    cert_file: str | None,
    key_file: str | None,
    client_ca_file: str | None,
    client_auth: ClientAuth,
) -> list[str]:
    """Combinations that can't work, in every environment."""
    problems = []
    if bool(cert_file) != bool(key_file):
        problems.append(f"{prefix}TLS_CERT_FILE and {prefix}TLS_KEY_FILE go together")
    if client_auth != "off" and not cert_file:
        problems.append(f"{prefix}TLS_CLIENT_AUTH needs the server to serve TLS")
    if client_auth != "off" and not client_ca_file:
        problems.append(f"{prefix}TLS_CLIENT_AUTH needs {prefix}TLS_CLIENT_CA_FILE")
    return problems


def uvicorn_tls_options(
    cert_file: str | None,
    key_file: str | None,
    client_ca_file: str | None,
    client_auth: ClientAuth,
) -> dict[str, Any]:
    """uvicorn ``ssl_*`` keyword arguments; empty when TLS is not configured.

    Files are checked here, at start-up, so a typo fails fast instead of at the first
    handshake.
    """
    if not cert_file:
        return {}
    for path in (cert_file, key_file, client_ca_file if client_auth != "off" else None):
        if path and not Path(path).is_file():
            raise TlsConfigError(f"TLS file not found: {path}")
    options: dict[str, Any] = {
        "ssl_certfile": cert_file,
        "ssl_keyfile": key_file,
        "ssl_cert_reqs": _CERT_REQS[client_auth],
    }
    if client_auth != "off":
        options["ssl_ca_certs"] = client_ca_file
    return options


def client_ssl_context(
    ca_file: str | None, cert_file: str | None = None, key_file: str | None = None
) -> ssl.SSLContext | None:
    """Context for an internal HTTPS client; ``None`` means the system defaults."""
    if not (ca_file or cert_file):
        return None
    context = ssl.create_default_context(cafile=ca_file)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if cert_file:
        if not key_file:
            raise TlsConfigError("a client certificate needs its key file")
        context.load_cert_chain(cert_file, key_file)
    return context


def _is_unix_socket(url: str) -> bool:
    parts = urlsplit(url)
    host = parse_qs(parts.query).get("host", [""])[0]
    return not parts.hostname or host.startswith("/")


def database_url_uses_tls(url: str) -> bool:
    query = parse_qs(urlsplit(url).query)
    modes = {v.lower() for key in ("ssl", "sslmode") for v in query.get(key, [])}
    return bool(modes & _DB_TLS_MODES) or _is_unix_socket(url)


def redis_url_uses_tls(url: str) -> bool:
    scheme = urlsplit(url).scheme
    return scheme in ("rediss", "unix")


def transport_problems(
    prefix: str,
    *,
    serves_tls: bool,
    terminated_by_proxy: bool,
    internal_tls: Literal["required", "not_required"],
    database_url: str | None,
    redis_url: str | None,
    internal_urls: dict[str, str | None],
    internal_only: bool = False,
) -> list[str]:
    """Plaintext links in a non-local deployment.

    ``internal_only`` marks a service nobody outside the platform calls (the gateway: only
    the API reaches it). Its own listener then follows ``internal_tls``, like the other
    internal links, instead of needing TLS or a proxy statement.
    """
    problems = []
    listener_ok = (
        serves_tls or terminated_by_proxy or (internal_only and internal_tls == "not_required")
    )
    if not listener_ok:
        problems.append(
            f"serve TLS ({prefix}TLS_CERT_FILE/{prefix}TLS_KEY_FILE) or set "
            f"{prefix}TLS_TERMINATED_BY_PROXY=true when a proxy in front does"
        )
    if internal_tls == "required":
        if database_url and not database_url_uses_tls(database_url):
            problems.append(
                f"{prefix}DATABASE_URL must use TLS (?ssl=require), or set "
                f"{prefix}INTERNAL_TLS=not_required on a private network"
            )
        if redis_url and not redis_url_uses_tls(redis_url):
            problems.append(
                f"{prefix}REDIS_URL must use rediss://, or set "
                f"{prefix}INTERNAL_TLS=not_required on a private network"
            )
        for name, url in internal_urls.items():
            if url and not url.startswith("https://"):
                problems.append(
                    f"{prefix}{name} must use https, or set "
                    f"{prefix}INTERNAL_TLS=not_required on a private network"
                )
    return problems
