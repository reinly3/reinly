"""Approval helpers: confirmation phrase, cursors, webhook signing (Phase 9)."""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from reinly_server.approvals.notify import payload, sign
from reinly_server.approvals.service import confirmation_phrase, decode_cursor, encode_cursor
from reinly_server.core.errors import ValidationFailedError

HASH = "sha256:" + "9328bbed" + "0" * 56


def test_confirmation_phrase_is_the_first_eight_hex_characters() -> None:
    assert confirmation_phrase(HASH) == "9328bbed"


def test_cursor_round_trip_and_garbage() -> None:
    assert decode_cursor(encode_cursor("apr_01JF0000000000000000000000")) == (
        "apr_01JF0000000000000000000000"
    )
    with pytest.raises(ValidationFailedError):
        decode_cursor("%%%not-base64")


def test_webhook_signature_is_hmac_over_timestamp_and_body() -> None:
    body = b'{"a":1}'
    expected = hmac.new(b"k", b"123." + body, hashlib.sha256).hexdigest()
    assert sign("k", "123", body) == f"sha256={expected}"
    assert sign("k", "124", body) != sign("k", "123", body)


def test_webhook_payload_leaves_out_parameters() -> None:
    approval: Any = SimpleNamespace(
        id="apr_1", flagged=True, required_approvals=2, expires_at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    action: Any = SimpleNamespace(
        id="act_1", agent_id="agt_1", type="db_write", resource="database:app_db",
        canonical_action={"parameters": {"sql": "UPDATE users SET pw = 'secret'"}},
    )  # fmt: skip
    body = payload(approval, action, "bot", "HIGH", "https://dash.example.test/")
    assert body["url"] == "https://dash.example.test/approvals/apr_1"
    assert "secret" not in str(body)
    assert payload(approval, action, "bot", "HIGH", None)["url"] is None
