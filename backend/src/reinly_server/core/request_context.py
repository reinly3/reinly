"""Request ID / correlation ID handling (task 3.1.7).

Every request gets a request ID:

* If the caller sends ``X-Request-ID`` with a safe value (8 to 128 chars of
  ``[A-Za-z0-9._:-]``), it is kept so a client (e.g. the SDK) can correlate its own logs.
* Otherwise a new ``req_<ULID>`` is generated. Unsafe values are dropped, not echoed,
  so they can't inject content into logs or headers.

The ID is stored in a context variable (picked up by logging and error responses) and
returned in the ``X-Request-ID`` response header by
:class:`reinly_server.core.middleware.RequestContextMiddleware`.
"""

from __future__ import annotations

import re
from contextvars import ContextVar

from reinly_server.core.ids import new_id

REQUEST_ID_HEADER = "x-request-id"
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)


def current_request_id() -> str | None:
    return request_id_var.get()


def accept_or_generate(incoming: str | None) -> str:
    if incoming and _SAFE_REQUEST_ID.match(incoming):
        return incoming
    return new_id("req")
