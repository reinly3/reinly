from __future__ import annotations

import pytest

from reinly_server.core.redaction import REDACTED, is_secret_key, redact, redact_text


@pytest.mark.parametrize(
    "key",
    ["password", "PASSWORD", "db_password", "access_token", "refresh-token", "x-api-key", "apiKey",
     "Authorization", "client_secret", "privateKey", "secret_key", "cookie", "aws_credentials"],
)  # fmt: skip
def test_secret_keys(key: str) -> None:
    assert is_secret_key(key)


@pytest.mark.parametrize(
    "key",
    ["input_tokens", "max_tokens", "key_prefix", "name", "resource", "total_tokens", "keyboard"],
)
def test_non_secret_keys(key: str) -> None:
    assert not is_secret_key(key)


# Fake secrets are assembled at runtime so secret scanners don't flag this file.
_AWS = "AKIA" + "ABCDEFGHIJKLMNOP"
_RK = "rk_" + "live_AbCdEfGhIjKlMnOp"
_GH = "ghp_" + "abcdefghijklmnopqrstuvwxyz0123"
_JWT = "eyJhbGciOiJIUzI1NiJ9" + ".eyJzdWIiOiIxMjM0In0" + ".c2lnbmF0dXJlLXZhbHVl"
_PEM = "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEow\n-----END RSA " + "PRIVATE KEY-----"
_PW = "s3cr3t" + "-value"


@pytest.mark.parametrize(
    ("text", "leaked"),
    [
        ("Authorization: Bearer abcdefghijklmnop123", "abcdefghijklmnop123"),
        ("dsn postgresql://reinly:" + "hunter2pass@db:5432/x", "hunter2pass"),
        ("key " + _RK, _RK),
        ("aws " + _AWS + " here", _AWS),
        ("gh " + _GH, _GH),
        ("jwt " + _JWT, "c2lnbmF0dXJlLXZhbHVl"),
        ("password=" + _PW + "; next", _PW),
        ('token: "quoted secret"', "quoted secret"),
        (_PEM, "MIIEow"),
    ],
)
def test_patterns_are_redacted(text: str, leaked: str) -> None:
    out = redact_text(text)
    assert leaked not in out
    assert REDACTED in out


def test_plain_text_is_untouched() -> None:
    text = "agent agt_01JFAKEAGENT00000000000000 read file:workspace:src/app.py"
    assert redact_text(text) == text


def test_nested_structures() -> None:
    value = {
        "user": "priya",
        "password": "x",
        "items": [{"api_key": "y", "note": "token=abc123"}, ("Bearer abcdefghijkl",)],
        "input_tokens": 120,
        "empty_secret": "",
        "flag": True,
    }
    assert redact(value) == {
        "user": "priya",
        "password": REDACTED,
        "items": [{"api_key": REDACTED, "note": "token=" + REDACTED}, ["Bearer " + REDACTED]],
        "input_tokens": 120,
        "empty_secret": "",
        "flag": True,
    }


def test_original_is_not_modified() -> None:
    value = {"password": "x"}
    redact(value)
    assert value == {"password": "x"}


def test_deep_nesting_is_cut_off() -> None:
    value: dict[str, object] = {}
    cursor = value
    for _ in range(50):
        nxt: dict[str, object] = {}
        cursor["a"] = nxt
        cursor = nxt
    cursor["note"] = "plain text"
    out = str(redact(value))
    assert "plain text" not in out
    assert REDACTED in out
