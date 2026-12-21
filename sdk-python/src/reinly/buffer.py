"""Offline buffering of log-only events (12.1.12): LLM token usage records.

Usage records are not decisions, so they may wait: they are queued in memory and sent in
batches (``POST /v1/usage``, up to 500 per request). If Reinly is unreachable they stay
queued and go with the next flush. The queue is bounded; when it is full the oldest
records are dropped and counted (``dropped``).

**Proposals are never buffered.** An action that can't be checked is not run.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from reinly.errors import InvalidAction, ReinlyError

logger = logging.getLogger("reinly.usage")

if TYPE_CHECKING:
    from reinly.transport import Transport

BATCH = 500


class UsageBuffer:
    def __init__(self, transport: Transport, max_records: int = 10_000) -> None:
        self.transport = transport
        self._queue: deque[dict[str, Any]] = deque()
        self.max_records = max_records
        self.dropped = 0
        self.rejected = 0  # records the server refused as invalid (not retried)
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._queue)

    def record(
        self,
        provider: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        *,
        action_id: str | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        item: dict[str, Any] = {
            "provider": provider[:64],
            "model": model[:128],
            "input_tokens": max(0, int(input_tokens)),
            "output_tokens": max(0, int(output_tokens)),
            "occurred_at": (occurred_at or datetime.now(UTC)).isoformat(),
        }
        if action_id:
            item["action_id"] = action_id
        with self._lock:
            if len(self._queue) >= self.max_records:
                self._queue.popleft()
                self.dropped += 1
            self._queue.append(item)

    def flush(self, *, raise_errors: bool = True) -> int:
        """Send everything queued. Returns how many records were accepted."""
        sent = 0
        while True:
            with self._lock:
                batch = [self._queue.popleft() for _ in range(min(BATCH, len(self._queue)))]
            if not batch:
                return sent
            try:
                self.transport.request(
                    "POST", "/v1/usage", json_body={"records": batch}, idempotent=False
                )
            except InvalidAction as error:
                # The server refused the batch as invalid (422). Sending it again can't
                # succeed and would block every later record, so drop it and count it.
                with self._lock:
                    self.rejected += len(batch)
                logger.warning("Reinly refused %d usage records as invalid: %s", len(batch), error)
                continue
            except ReinlyError:
                with self._lock:  # put them back, in order, for the next flush
                    self._queue.extendleft(reversed(batch))
                    while len(self._queue) > self.max_records:
                        self._queue.popleft()
                        self.dropped += 1
                if raise_errors:
                    raise
                return sent
            sent += len(batch)
