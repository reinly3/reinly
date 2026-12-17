"""Outermost application middleware: request ID, access log, last-resort error handling.

Pure ASGI (not ``BaseHTTPMiddleware``) so the request-ID context variable is visible to
endpoints and exception handlers.

* Sets the request ID (:mod:`reinly_server.core.request_context`) and returns it in the
  ``X-Request-ID`` header of **every** response, including errors.
* Writes one access-log line per request: method, path (never the query string, which
  may contain secrets), status, duration; and records Prometheus metrics labelled by
  route template (``core.metrics``).
* If an exception escapes the app before a response started, it answers
  ``500 INTERNAL_ERROR`` itself (fail closed, no internal detail) instead of letting the
  server's default handler produce a non-Problem response without a request ID.
"""

from __future__ import annotations

import json
import logging
import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from reinly_server.core.errors import PROBLEM_MEDIA_TYPE, ErrorCode, problem_body
from reinly_server.core.metrics import Metrics
from reinly_server.core.request_context import REQUEST_ID_HEADER, accept_or_generate, request_id_var

access_logger = logging.getLogger("reinly.access")
error_logger = logging.getLogger("reinly.errors")


def route_template(scope: Scope) -> str:
    """The matched route's path template, e.g. /v1/agents/{agent_id}; "unmatched" otherwise."""
    route = scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else "unmatched"


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp, metrics: Metrics | None = None) -> None:
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = None
        for name, value in scope.get("headers", []):
            if name.decode("latin-1").lower() == REQUEST_ID_HEADER:
                incoming = value.decode("latin-1")
                break
        request_id = accept_or_generate(incoming)
        token = request_id_var.set(request_id)
        scope.setdefault("state", {})["request_id"] = request_id
        started_at = time.perf_counter()
        status_code = 500
        response_started = False

        async def send_with_header(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                headers = [
                    (k, v) for k, v in message.get("headers", []) if k.lower() != b"x-request-id"
                ]
                headers.append((b"x-request-id", request_id.encode("latin-1")))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_header)
        except Exception:
            error_logger.exception("unhandled exception")
            if response_started:
                raise
            body = json.dumps(
                problem_body(ErrorCode.INTERNAL_ERROR, instance=scope.get("path"))
            ).encode("utf-8")
            await send_with_header(
                {
                    "type": "http.response.start",
                    "status": 500,
                    "headers": [
                        (b"content-type", PROBLEM_MEDIA_TYPE.encode()),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send_with_header({"type": "http.response.body", "body": body})
        finally:
            duration_s = time.perf_counter() - started_at
            route = route_template(scope)
            access_logger.info(
                "request completed",
                extra={
                    "http_method": scope.get("method"),
                    "http_path": scope.get("path"),
                    "http_route": route,
                    "http_status": status_code,
                    "duration_ms": round(duration_s * 1000, 2),
                },
            )
            if self.metrics is not None:
                self.metrics.observe(str(scope.get("method")), route, status_code, duration_s)
            request_id_var.reset(token)
