from __future__ import annotations

import json
import logging
import sys

from reinly_server.core.log_config import JsonFormatter
from reinly_server.core.redaction import REDACTED
from reinly_server.core.request_context import request_id_var


def _record(
    msg: str, *args: object, extra: dict[str, object] | None = None, exc: bool = False
) -> logging.LogRecord:
    exc_info = sys.exc_info() if exc else None
    record = logging.getLogger("reinly.test").makeRecord(
        "reinly.test", logging.WARNING, __file__, 1, msg, args, exc_info, extra=extra
    )
    return record


def _format(record: logging.LogRecord) -> dict[str, object]:
    out = JsonFormatter(service="reinly-api", env="test").format(record)
    assert "\n" not in out  # one JSON object per line
    parsed: dict[str, object] = json.loads(out)
    return parsed


def test_json_fields() -> None:
    data = _format(_record("agent %s registered", "coder", extra={"agent_id": "agt_x", "count": 3}))
    assert data["level"] == "warning"
    assert data["logger"] == "reinly.test"
    assert data["message"] == "agent coder registered"
    assert data["service"] == "reinly-api"
    assert data["env"] == "test"
    assert data["agent_id"] == "agt_x"
    assert data["count"] == 3
    assert str(data["ts"]).endswith("Z")
    assert "request_id" not in data


def test_request_id_is_included() -> None:
    token = request_id_var.set("req_01JFAKEREQ0000000000000000")
    try:
        data = _format(_record("hello"))
    finally:
        request_id_var.reset(token)
    assert data["request_id"] == "req_01JFAKEREQ0000000000000000"


def test_secrets_in_message_and_extra_are_redacted() -> None:
    data = _format(
        _record(
            "connecting to %s",
            "postgresql://reinly:" + "hunter2pass@db/x",
            extra={"password": "p@ss", "headers": {"Authorization": "Bearer abcdefghijkl1234"}},
        )
    )
    text = json.dumps(data)
    assert "hunter2pass" not in text
    assert "p@ss" not in text
    assert "abcdefghijkl1234" not in text
    assert data["password"] == REDACTED


def test_exceptions_are_included_and_redacted() -> None:
    try:
        raise RuntimeError("token=leaky-secret-value")
    except RuntimeError:
        data = _format(_record("failed", exc=True))
    assert "RuntimeError" in str(data["exception"])
    assert "leaky-secret-value" not in str(data["exception"])
