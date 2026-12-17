"""Structured JSON logging with secret redaction (task 3.1.9).

Every log record becomes one JSON object per line on stdout::

    {"ts": "2026-12-17T09:15:02.123Z", "level": "info", "logger": "reinly.access",
     "message": "request completed", "service": "reinly-api", "env": "local",
     "request_id": "req_01JF…", "http_status": 200, ...}

* Fields passed with ``extra={...}`` are included as top-level keys.
* The message, extra fields and exception text all go through
  :func:`reinly_server.core.redaction.redact`, so a secret that slips into a log call is
  masked before it is written.
* The current request ID (``request_context``) is added automatically.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from reinly_server.core.config import Settings
from reinly_server.core.redaction import redact, redact_text
from reinly_server.core.request_context import current_request_id

# Attributes every LogRecord has; anything else on the record came from `extra=`.
_STANDARD_ATTRS = frozenset(
    vars(logging.LogRecord("x", logging.INFO, "x", 0, "x", None, None)).keys()
) | {"message", "asctime", "taskName"}


class JsonFormatter(logging.Formatter):
    def __init__(self, *, service: str, env: str) -> None:
        super().__init__()
        self.service = service
        self.env = env

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": redact_text(record.getMessage()),
            "service": self.service,
            "env": self.env,
        }
        request_id = current_request_id()
        if request_id:
            payload["request_id"] = request_id
        extras = {
            k: v
            for k, v in vars(record).items()
            if k not in _STANDARD_ATTRS and not k.startswith("_")
        }
        if extras:
            payload.update(redact(extras))
        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(settings: Settings) -> None:
    """Route all logging (app, uvicorn, SQLAlchemy) through one JSON handler on stdout."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service=settings.service_name, env=settings.env))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(settings.log_level.upper())
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers[:] = []
        lg.propagate = True
    # uvicorn's own access log duplicates ours and logs query strings: keep it quiet.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
