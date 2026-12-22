"""Execution output reaches the agent (bug found in the 18.19 system test).

The gateway's executors store what an action produced under their own keys; the API used
to drop everything but the status, so an agent in gateway mode never saw the file it read,
the command's output, the HTTP body or the query rows.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from reinly_server.actions.models import Execution
from reinly_server.actions.router import result_out

STARTED = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)


def execution(result: dict[str, Any], **fields: Any) -> Execution:
    return Execution(
        id="exe_01JF0000000000000000000000", tenant_id="ten_01JF0000000000000000000000",
        action_id="act_01JF0000000000000000000000", source="gateway", status="succeeded",
        started_at=STARTED, finished_at=STARTED + timedelta(milliseconds=12), result=result,
        **fields,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ({"content": "hello\n", "bytes": 6, "truncated": False}, {"content": "hello\n"}),
        (
            {"stdout": "ok\n", "stderr": "warn\n", "truncated": True},
            {"stdout": "ok\n", "stderr": "warn\n", "stdout_truncated": True},
        ),
        ({"status_code": 200, "headers": {}, "body": '{"a": 1}', "truncated": False},
         {"response_body": '{"a": 1}'}),
        ({"rows": [{"id": 1}], "truncated": False}, {"rows": [{"id": 1}]}),
        ({"error": "timed out after 30s"}, {"error_message": "timed out after 30s"}),
        ({"_purged": True}, {"content": None, "stdout": None, "rows": None}),
    ],
)  # fmt: skip
def test_each_executor_output_is_returned(stored: dict[str, Any], expected: dict[str, Any]) -> None:
    out = result_out(execution(stored))
    assert out is not None
    dumped = out.model_dump()
    for key, value in expected.items():
        assert dumped[key] == value, key
    assert dumped["duration_ms"] == 12
    assert isinstance(dumped["stdout_truncated"], bool)
