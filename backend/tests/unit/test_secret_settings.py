"""Every secret setting is typed as a secret (task 18.5).

A ``SecretStr`` never prints its value in ``repr``, ``str``, logs or tracebacks. A secret
typed as a plain ``str`` would. This test finds settings by name and fails if a new one
is added with the wrong type, so the inventory in docs/security/secrets-audit.md stays
complete.
"""

from __future__ import annotations

import re
import typing

from pydantic import SecretStr

from reinly_server.core.config import Settings

SECRET_NAME = re.compile(
    r"(secret|password|token|pepper|kek|authorization|credential|private_key|_url$)"
)
# Matched by name but not secrets: durations, counts, flags and public URLs.
NOT_SECRET = re.compile(r"(_ttl_s|_per_minute|_s$|_enabled$|_require|_attempts|_issuer)")
PUBLIC_URLS = {
    "gateway_url", "oidc_redirect_uri", "siem_http_url", "approval_webhook_url",
    "dashboard_url", "public_url", "otel_exporter_otlp_endpoint", "slack_api_url",
}  # fmt: skip


def secret_fields() -> list[str]:
    return [
        name
        for name in Settings.model_fields
        if SECRET_NAME.search(name) and not NOT_SECRET.search(name) and name not in PUBLIC_URLS
    ]


def test_secret_settings_are_secret_str() -> None:
    names = secret_fields()
    assert {"secret_key", "database_url", "redis_url"} <= set(names)
    wrong = []
    for name in names:
        annotation = Settings.model_fields[name].annotation
        if SecretStr not in (annotation, *typing.get_args(annotation)):
            wrong.append(name)
    assert wrong == []


def test_settings_never_print_secret_values() -> None:
    marker = "fake-" + "do-not-print-0123456789abcdef0123456789"
    settings = Settings(
        secret_key=marker,
        database_url=f"postgresql+asyncpg://app:{marker}@db/app",
        redis_url=f"redis://:{marker}@redis:6379/0",
        metrics_token=marker,
        bootstrap_admin_password=marker,
    )
    for rendering in (repr(settings), str(settings), settings.model_dump_json()):
        assert marker not in rendering
