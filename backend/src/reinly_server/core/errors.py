"""Global error handling and RFC 9457 Problem Details responses (task 3.1.6).

The catalogue of codes is docs/architecture/11-errors-and-exceptions.md §3.1; a unit
test keeps :class:`ErrorCode` identical to the OpenAPI ``Problem.code`` enum.

Rules:

* Every error response is ``application/problem+json`` with a stable ``code`` and the
  ``request_id``.
* Unexpected exceptions become ``500 INTERNAL_ERROR`` with **no** internal detail in the
  body (handled in ``core.middleware``); the stack trace goes to the (redacted) log with
  the same request ID.
* Callers treat 5xx as deny: nothing in this module can turn an error into success.
"""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from reinly_server.core.request_context import current_request_id

logger = logging.getLogger("reinly.errors")

PROBLEM_MEDIA_TYPE = "application/problem+json"
ERROR_TYPE_BASE = "https://reinly.dev/errors/"


class ErrorCode(StrEnum):
    AUTH_INVALID_CREDENTIALS = "AUTH_INVALID_CREDENTIALS"
    AUTH_TOKEN_EXPIRED = "AUTH_TOKEN_EXPIRED"  # noqa: S105 - an error code, not a password
    AUTH_MFA_REQUIRED = "AUTH_MFA_REQUIRED"
    FORBIDDEN = "FORBIDDEN"
    AGENT_SUSPENDED = "AGENT_SUSPENDED"
    AGENT_DEACTIVATED = "AGENT_DEACTIVATED"
    KILL_SWITCH_ACTIVE = "KILL_SWITCH_ACTIVE"
    NOT_FOUND = "NOT_FOUND"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    CONFLICT = "CONFLICT"
    APPROVAL_ALREADY_DECIDED = "APPROVAL_ALREADY_DECIDED"
    APPROVAL_SELF_FORBIDDEN = "APPROVAL_SELF_FORBIDDEN"
    APPROVAL_CONFIRMATION_MISMATCH = "APPROVAL_CONFIRMATION_MISMATCH"
    ACTION_NOT_EXECUTABLE = "ACTION_NOT_EXECUTABLE"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    ACTION_TOO_LARGE = "ACTION_TOO_LARGE"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    TARGET_INVALID = "TARGET_INVALID"
    POLICY_INVALID = "POLICY_INVALID"
    RATE_LIMITED = "RATE_LIMITED"
    GOVERNANCE_UNAVAILABLE = "GOVERNANCE_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


# code -> (HTTP status, title, retryable)
ERROR_SPECS: dict[ErrorCode, tuple[int, str, bool]] = {
    ErrorCode.AUTH_INVALID_CREDENTIALS: (401, "Invalid credentials", False),
    ErrorCode.AUTH_TOKEN_EXPIRED: (401, "Token expired", True),
    ErrorCode.AUTH_MFA_REQUIRED: (401, "Multi-factor authentication required", False),
    ErrorCode.FORBIDDEN: (403, "Not allowed", False),
    ErrorCode.AGENT_SUSPENDED: (403, "Agent is suspended", False),
    ErrorCode.AGENT_DEACTIVATED: (403, "Agent is deactivated", False),
    ErrorCode.KILL_SWITCH_ACTIVE: (403, "All agents are stopped", False),
    ErrorCode.NOT_FOUND: (404, "Not found", False),
    ErrorCode.METHOD_NOT_ALLOWED: (405, "Method not allowed", False),
    ErrorCode.CONFLICT: (409, "Conflict", False),
    ErrorCode.APPROVAL_ALREADY_DECIDED: (409, "Approval already decided", False),
    ErrorCode.APPROVAL_SELF_FORBIDDEN: (403, "You can't approve your own agent's action", False),
    ErrorCode.APPROVAL_CONFIRMATION_MISMATCH: (422, "Confirmation doesn't match", False),
    ErrorCode.ACTION_NOT_EXECUTABLE: (409, "Action is not approved for execution", False),
    ErrorCode.IDEMPOTENCY_CONFLICT: (409, "Idempotency key reused with a different action", False),
    ErrorCode.ACTION_TOO_LARGE: (413, "Action too large", False),
    ErrorCode.VALIDATION_ERROR: (422, "Invalid request", False),
    ErrorCode.TARGET_INVALID: (422, "Invalid target", False),
    ErrorCode.POLICY_INVALID: (422, "Invalid policy", False),
    ErrorCode.RATE_LIMITED: (429, "Too many requests", True),
    ErrorCode.GOVERNANCE_UNAVAILABLE: (503, "Governance unavailable", True),
    ErrorCode.INTERNAL_ERROR: (500, "Internal error", True),
}


class ReinlyError(Exception):
    """Base class for errors that map to a Problem Details response."""

    code: ErrorCode = ErrorCode.INTERNAL_ERROR

    def __init__(
        self,
        detail: str | None = None,
        *,
        code: ErrorCode | None = None,
        action_id: str | None = None,
        errors: list[dict[str, str]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        if code is not None:
            self.code = code
        self.detail = detail
        self.action_id = action_id
        self.errors = errors
        self.headers = headers or {}
        super().__init__(detail or self.code.value)

    @property
    def status(self) -> int:
        return ERROR_SPECS[self.code][0]


class NotFoundError(ReinlyError):
    code = ErrorCode.NOT_FOUND


class ConflictError(ReinlyError):
    code = ErrorCode.CONFLICT


class ForbiddenError(ReinlyError):
    code = ErrorCode.FORBIDDEN


class ValidationFailedError(ReinlyError):
    code = ErrorCode.VALIDATION_ERROR


class GovernanceUnavailableError(ReinlyError):
    code = ErrorCode.GOVERNANCE_UNAVAILABLE


def problem_body(
    code: ErrorCode,
    *,
    detail: str | None = None,
    instance: str | None = None,
    action_id: str | None = None,
    errors: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    status, title, retryable = ERROR_SPECS[code]
    body: dict[str, Any] = {
        "type": ERROR_TYPE_BASE + code.value.lower().replace("_", "-"),
        "title": title,
        "status": status,
        "code": code.value,
        "request_id": current_request_id() or "unknown",
        "retryable": retryable,
    }
    if detail:
        body["detail"] = detail
    if instance:
        body["instance"] = instance
    if action_id:
        body["action_id"] = action_id
    if errors:
        body["errors"] = errors
    return body


def problem_response(
    code: ErrorCode,
    *,
    detail: str | None = None,
    instance: str | None = None,
    action_id: str | None = None,
    errors: list[dict[str, str]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = problem_body(code, detail=detail, instance=instance, action_id=action_id, errors=errors)
    return JSONResponse(
        body, status_code=body["status"], media_type=PROBLEM_MEDIA_TYPE, headers=headers
    )


def _pointer(loc: tuple[int | str, ...]) -> str:
    # FastAPI locations look like ("body", "action", "type") or ("query", "limit").
    parts = [str(p).replace("~", "~0").replace("/", "~1") for p in loc]
    if parts and parts[0] == "body":
        parts = parts[1:]
    return "/" + "/".join(parts)


_HTTP_STATUS_CODES = {
    401: ErrorCode.AUTH_INVALID_CREDENTIALS,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.METHOD_NOT_ALLOWED,
    409: ErrorCode.CONFLICT,
    413: ErrorCode.ACTION_TOO_LARGE,
    422: ErrorCode.VALIDATION_ERROR,
    429: ErrorCode.RATE_LIMITED,
    503: ErrorCode.GOVERNANCE_UNAVAILABLE,
}


async def _handle_reinly_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ReinlyError)  # noqa: S101 - registered for ReinlyError only
    if exc.status >= 500:
        logger.error("request failed: %s", exc.code.value, exc_info=exc)
    return problem_response(
        exc.code,
        detail=exc.detail,
        instance=request.url.path,
        action_id=exc.action_id,
        errors=exc.errors,
        headers=exc.headers,
    )


async def _handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    errors = [
        {"pointer": _pointer(tuple(e.get("loc", ()))), "message": str(e.get("msg", ""))}
        for e in exc.errors()
    ]
    return problem_response(ErrorCode.VALIDATION_ERROR, instance=request.url.path, errors=errors)


async def _handle_http_exception(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)  # noqa: S101
    code = _HTTP_STATUS_CODES.get(exc.status_code)
    if code is None:
        code = ErrorCode.INTERNAL_ERROR if exc.status_code >= 500 else ErrorCode.VALIDATION_ERROR
    headers = dict(exc.headers) if exc.headers else None
    return problem_response(code, instance=request.url.path, headers=headers)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ReinlyError, _handle_reinly_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    # Unexpected exceptions are answered by RequestContextMiddleware (core.middleware),
    # so the 500 response still carries the request ID.
