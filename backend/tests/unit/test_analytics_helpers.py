"""Analytics helpers that need no database (Phase 16)."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from reinly_server.analytics.alerts import decimal_text
from reinly_server.analytics.reports import iso_week, last_week, to_markdown, week_window
from reinly_server.analytics.service import TtlCache, Window


def test_iso_weeks_and_windows() -> None:
    assert iso_week(date(2026, 12, 21)) == "2026-W52"
    assert iso_week(date(2027, 1, 1)) == "2026-W53"  # ISO year differs from calendar year
    w = week_window("2026-W53")
    assert (w.first, w.last) == (date(2026, 12, 28), date(2027, 1, 3))
    assert w.start == datetime(2026, 12, 28, tzinfo=UTC)
    assert w.end == datetime(2027, 1, 4, tzinfo=UTC)
    assert last_week(datetime(2026, 12, 21, 0, 5, tzinfo=UTC)) == "2026-W51"


def test_window_end_is_exclusive_next_midnight() -> None:
    w = Window(date(2026, 3, 1), date(2026, 3, 1))
    assert (w.end - w.start).days == 1


@pytest.mark.parametrize(
    ("value", "text"),
    [(Decimal("5.0000"), "5"), (Decimal("2.5000"), "2.5"), (Decimal("100"), "100"),
     (Decimal("0.0001"), "0.0001"), (Decimal("1E+3"), "1000")],
)  # fmt: skip
def test_decimal_text(value: Decimal, text: str) -> None:
    assert decimal_text(value) == text


def test_cache_expires_and_evicts_oldest() -> None:
    cache = TtlCache(ttl_s=0.0, size=2)
    calls: list[str] = []

    async def compute(tag: str) -> str:
        calls.append(tag)
        return tag

    async def run() -> None:
        await cache.get(("a",), lambda: compute("a"))
        await cache.get(("a",), lambda: compute("a"))  # ttl 0: recomputed

    asyncio.run(run())
    assert calls == ["a", "a"]
    small = TtlCache(ttl_s=60, size=2)

    async def fill() -> None:
        for key in ("a", "b", "c"):
            await small.get((key,), lambda k=key: compute(k))  # type: ignore[misc]
        await small.get(("a",), lambda: compute("a-again"))

    calls.clear()
    asyncio.run(fill())
    assert calls == ["a", "b", "c", "a-again"]  # "a" was evicted when "c" arrived


def report(**extra: Any) -> dict[str, Any]:
    stats = {"total": 0, "approved": 0, "rejected": 0, "expired": 0, "approve_rate": None,
             "response_minutes": {"p50": None, "p90": None, "mean": None}}  # fmt: skip
    return {
        "week": "2026-W51", "from": date(2026, 12, 14), "to": date(2026, 12, 20), "actions": 0,
        "by_category": {"LOW": 0, "MEDIUM": 0, "HIGH": 0, "PROHIBITED": 0},
        "blocked": {"blocked": 0, "by_reason": []}, "cost_usd": "0.00", "alerts_fired": 0,
        "approvals": stats, "top": {"agents": [], "targets": []}, **extra,
    }  # fmt: skip


def test_markdown_handles_empty_weeks_and_escapes_names() -> None:
    empty = to_markdown(report())
    assert "Approve rate: n/a" in empty
    assert "No high-risk or prohibited actions this week." in empty
    agents = [{"name": "evil|name\nwith newline", "high": 1, "prohibited": 0, "avg_score": 70.0}]
    md = to_markdown(report(top={"agents": agents, "targets": []}))
    row = next(line for line in md.splitlines() if line.startswith("| evil"))
    assert row == "| evil\\|name with newline | 1 | 0 | 70.0 |"
