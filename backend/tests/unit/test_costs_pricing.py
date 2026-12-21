"""Cost accuracy (15.12): exact decimal arithmetic, price matching and usage parsing."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from reinly_server.costs.pricing import (
    STARTER_PRICES,
    cost_usd,
    find_price,
    usage_from_response,
)

T0 = datetime(2026, 12, 1, tzinfo=UTC)


@dataclass
class Price:
    id: str
    provider: str
    model: str
    input_per_mtok: Decimal
    output_per_mtok: Decimal
    effective_from: datetime


def price(model: str, inp: str, out: str, at: datetime = T0, provider: str = "openai") -> Price:
    return Price(f"prc_{model}_{at.isoformat()}", provider, model, Decimal(inp), Decimal(out), at)


@pytest.mark.parametrize(
    ("inp", "out", "per_in", "per_out", "expected"),
    [
        (1_000_000, 0, "5.00", "30.00", "5.0000000000"),
        (0, 1_000_000, "5.00", "30.00", "30.0000000000"),
        (1234, 567, "2.50", "15.00", "0.0115900000"),  # 0.003085 + 0.008505
        (1, 1, "0.10", "0.40", "0.0000005000"),
        (1, 0, "0.000001", "0", "0.0000000000"),  # 1e-12 rounds to 0 at 10 places
        (3, 0, "0.00005", "0", "0.0000000002"),  # 1.5e-10 rounds half up
        (0, 0, "10", "50", "0.0000000000"),
        (123_456_789, 98_765_432, "10.00", "50.00", "6172.8394900000"),
    ],
)
def test_cost_is_exact(inp: int, out: int, per_in: str, per_out: str, expected: str) -> None:
    result = cost_usd(inp, out, price("m", per_in, per_out))
    assert result == Decimal(expected)
    assert isinstance(result, Decimal)
    assert result.as_tuple().exponent == -10


def test_summing_many_small_calls_has_no_float_drift() -> None:
    p = price("m", "0.30", "1.20")
    total = sum((cost_usd(333, 77, p) for _ in range(100_000)), Decimal(0))
    assert total == Decimal("19.230000")  # 100,000 x 0.0001923 exactly
    assert total == cost_usd(333, 77, p) * 100_000


def test_exact_model_beats_prefix_and_longest_prefix_wins() -> None:
    rows = [price("gpt-5.4", "2.50", "15"), price("gpt-5.4-mini", "0.75", "4.50")]
    assert find_price(rows, "openai", "gpt-5.4-mini", T0) is rows[1]
    assert find_price(rows, "openai", "gpt-5.4-mini-2026-03-01", T0) is rows[1]
    assert find_price(rows, "openai", "gpt-5.4", T0) is rows[0]
    assert find_price(rows, "OpenAI", "GPT-5.4", T0) is rows[0]  # case-insensitive


def test_prefix_must_end_on_a_separator() -> None:
    rows = [price("gpt-5", "1", "1")]
    assert find_price(rows, "openai", "gpt-50", T0) is None
    assert find_price(rows, "openai", "gpt-5-turbo", T0) is rows[0]


def test_price_in_force_at_the_time_of_use() -> None:
    old = price("m", "1", "2", T0)
    new = price("m", "3", "4", T0 + timedelta(days=10))
    rows = [old, new]
    assert find_price(rows, "openai", "m", T0 + timedelta(days=5)) is old
    assert find_price(rows, "openai", "m", T0 + timedelta(days=10)) is new
    # Before the first price, the first price applies (backfill), never a later one.
    assert find_price(rows, "openai", "m", T0 - timedelta(days=30)) is old


def test_other_providers_never_match() -> None:
    assert find_price([price("m", "1", "1", provider="openai")], "anthropic", "m", T0) is None


def test_starter_prices_are_sane() -> None:
    assert len({(p.provider, p.model) for p in STARTER_PRICES}) == len(STARTER_PRICES)
    for p in STARTER_PRICES:
        assert p.provider == p.provider.lower()
        assert p.model == p.model.lower()
        assert Decimal(0) < p.input_per_mtok <= p.output_per_mtok
        assert p.source.startswith("https://")


@pytest.mark.parametrize(
    ("host", "body", "expected"),
    [
        (
            "api.openai.com",
            {"model": "gpt-5.4", "usage": {"prompt_tokens": 10, "completion_tokens": 3}},
            ("openai", "gpt-5.4", 10, 3),
        ),
        (
            "api.openai.com",
            {"model": "gpt-5.5", "usage": {"input_tokens": 4, "output_tokens": 2}},
            ("openai", "gpt-5.5", 4, 2),
        ),
        (
            "API.ANTHROPIC.COM",
            {"model": "Claude-Haiku-4-5", "usage": {"input_tokens": 9, "output_tokens": 1}},
            ("anthropic", "claude-haiku-4-5", 9, 1),
        ),
        ("example.com", {"model": "x", "usage": {"input_tokens": 1, "output_tokens": 1}}, None),
        ("api.openai.com", {"model": "x"}, None),
        ("api.openai.com", {"model": "x", "usage": {"input_tokens": -1, "output_tokens": 1}}, None),
        (
            "api.openai.com",
            {"model": "x", "usage": {"input_tokens": True, "output_tokens": 1}},
            None,
        ),
        ("api.openai.com", ["not", "a", "dict"], None),
    ],
)
def test_usage_from_llm_responses(host: str, body: object, expected: object) -> None:
    assert usage_from_response(host, body) == expected
