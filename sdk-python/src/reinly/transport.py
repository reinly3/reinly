"""HTTP transport: auth tokens, retries with backoff, circuit breaker (12.1.2, 12.1.11).

Standard library only (``urllib``), so the SDK adds no dependencies to an agent.

* **Tokens:** the API key is exchanged for a short-lived agent token
  (``POST /v1/auth/token``), refreshed a minute before expiry, and once more if the API
  says it expired. The API key itself is only ever sent to that endpoint.
* **Retries:** only idempotent requests (reads, and proposals, which always carry an
  idempotency key) are retried, on network errors, 429 (honouring ``Retry-After``) and
  502/503/504, with exponential backoff and jitter, at most ``max_retries`` times.
* **Circuit breaker:** after ``circuit_failure_threshold`` consecutive infrastructure
  failures, calls fail at once with ``GovernanceUnavailable`` for ``circuit_reset_s``; then
  one trial request is let through.

Every failure ends in an exception. Nothing here ever returns "allowed" on its own.
"""

from __future__ import annotations

import json
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from reinly._version import __version__
from reinly.config import ReinlyConfig
from reinly.errors import (
    AuthenticationError,
    GovernanceUnavailable,
    RateLimited,
    ReinlyError,
    from_problem,
)

RETRY_STATUSES = frozenset({429, 502, 503, 504})
TOKEN_MARGIN_S = 60


@dataclass
class Response:
    status: int
    body: Any
    request_id: str | None


class CircuitBreaker:
    def __init__(self, threshold: int, reset_s: float) -> None:
        self.threshold = threshold
        self.reset_s = reset_s
        self.failures = 0
        self.opened_at: float | None = None
        self._lock = threading.Lock()

    def before(self) -> None:
        with self._lock:
            if self.opened_at is None:
                return
            if time.monotonic() - self.opened_at < self.reset_s:
                raise GovernanceUnavailable(
                    "Reinly is unavailable (circuit open); the governed call was not made",
                    code="CIRCUIT_OPEN",
                )
            self.opened_at = None  # half open: let one request try
            self.failures = self.threshold - 1

    def success(self) -> None:
        with self._lock:
            self.failures, self.opened_at = 0, None

    def failure(self) -> None:
        with self._lock:
            self.failures += 1
            if self.failures >= self.threshold:
                self.opened_at = time.monotonic()

    @property
    def is_open(self) -> bool:
        with self._lock:
            return self.opened_at is not None and time.monotonic() - self.opened_at < self.reset_s


class Transport:
    def __init__(self, config: ReinlyConfig) -> None:
        self.config = config
        self.breaker = CircuitBreaker(config.circuit_failure_threshold, config.circuit_reset_s)
        self._token: str | None = None
        self._token_expires = 0.0
        self.agent_id: str | None = None
        self._token_lock = threading.Lock()
        self.user_agent = f"reinly-python/{__version__}"
        self._ssl = config.ssl_context()  # 18.6: private CA and client certificate (mTLS)

    # ------------------------------------------------------------ tokens

    def token(self, *, force: bool = False) -> str:
        with self._token_lock:
            if not force and self._token and time.time() < self._token_expires - TOKEN_MARGIN_S:
                return self._token
            response = self._send(
                "POST",
                "/v1/auth/token",
                None,
                None,
                headers={"Authorization": f"Bearer {self.config.api_key}"},
                timeout=self.config.read_timeout,
            )
            body = response.body if isinstance(response.body, dict) else {}
            if response.status != 200 or "access_token" not in body:
                raise self._error(response)
            self._token = str(body["access_token"])
            self._token_expires = time.time() + float(body.get("expires_in", 900))
            self.agent_id = body.get("agent_id")
            return self._token

    # ------------------------------------------------------------ requests

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        idempotent: bool | None = None,
        extra_timeout: float = 0.0,
    ) -> Response:
        """Send an authenticated request. Returns 2xx responses; raises for everything else."""
        retryable = (method == "GET") if idempotent is None else idempotent
        attempts = (
            1 if self.config.dev_fast_fail else 1 + (self.config.max_retries if retryable else 0)
        )
        last: ReinlyError | None = None
        refreshed = False
        attempt = 0
        while attempt < attempts:
            attempt += 1
            if not self.config.dev_fast_fail:
                self.breaker.before()
            try:
                token = self.token()
                response = self._send(
                    method,
                    path,
                    json_body,
                    params,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=self.config.read_timeout + extra_timeout,
                )
            except GovernanceUnavailable as error:
                self.breaker.failure()
                last = error
                self._sleep(attempt, None, attempts)
                continue
            if response.status == 401 and not refreshed:
                refreshed = True
                attempt -= 1  # a token refresh is not a retry
                self.token(force=True)
                continue
            if response.status in RETRY_STATUSES:
                failure = self._error(response)
                if response.status != 429:
                    self.breaker.failure()
                last = failure
                retry_after = failure.retry_after if isinstance(failure, RateLimited) else None
                self._sleep(attempt, retry_after, attempts)
                continue
            self.breaker.success()
            if 200 <= response.status < 300:
                return response
            raise self._error(response)
        assert last is not None  # noqa: S101 - the loop ran at least once
        if self.config.dev_fast_fail and isinstance(last, GovernanceUnavailable):
            last.message += f" (is the Reinly API running at {self.config.base_url}?)"
        raise last

    def _sleep(self, attempt: int, retry_after: float | None, attempts: int) -> None:
        if attempt >= attempts:
            return
        delay = min(self.config.backoff_max, self.config.backoff_base * 2 ** (attempt - 1))
        delay = delay * (0.5 + random.random() / 2)  # noqa: S311 - jitter, not security
        if retry_after is not None:
            delay = max(delay, min(retry_after, 30.0))
        time.sleep(delay)

    def _send(
        self,
        method: str,
        path: str,
        json_body: Any,
        params: dict[str, Any] | None,
        *,
        headers: dict[str, str],
        timeout: float,
    ) -> Response:
        url = self.config.base_url.rstrip("/") + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        data = None
        all_headers = {"Accept": "application/json", "User-Agent": self.user_agent, **headers}
        if json_body is not None:
            data = json.dumps(json_body, separators=(",", ":")).encode()
            all_headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, method=method, headers=all_headers)  # noqa: S310 - http(s) only, checked in config
        try:
            with urllib.request.urlopen(request, timeout=timeout, context=self._ssl) as raw:  # noqa: S310
                return self._read(raw.status, raw.read(), raw.headers.get("X-Request-ID"))
        except urllib.error.HTTPError as error:
            body = error.read()
            request_id = error.headers.get("X-Request-ID") if error.headers else None
            response = self._read(error.code, body, request_id)
            retry_after = error.headers.get("Retry-After") if error.headers else None
            if error.code == 429 and retry_after and isinstance(response.body, dict):
                response.body.setdefault("retry_after", retry_after)
            return response
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as error:
            raise GovernanceUnavailable(
                f"Reinly could not be reached ({type(error).__name__}); "
                "the governed call was not made",
                code="GOVERNANCE_UNAVAILABLE",
            ) from error

    @staticmethod
    def _read(status: int, raw: bytes, request_id: str | None) -> Response:
        body: Any
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = {"detail": raw[:200].decode("utf-8", "replace")}
        return Response(status, body, request_id)

    @staticmethod
    def _error(response: Response) -> ReinlyError:
        body = response.body if isinstance(response.body, dict) else {}
        error = from_problem(response.status, body, response.request_id)
        if response.status == 401 and not isinstance(error, AuthenticationError):
            return AuthenticationError(error.message, code=error.code, payload=body)
        return error
