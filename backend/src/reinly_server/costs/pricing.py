"""Cost calculation (15.4) and price matching. Pure functions; no database access.

cost = input_tokens * input_per_mtok / 1,000,000 + output_tokens * output_per_mtok / 1,000,000,
in ``Decimal`` and rounded half-up to 10 decimal places, the precision of
``llm_usage.cost_usd``. That keeps sums of many small calls exact to the cent (rounding each
call to micro-dollars would lose up to $0.0000005 per call). Floats are never used for money.

A usage record's model is matched to a price row of the same provider by exact model name
first, then by the longest priced model name that is a prefix of the reported one on a
separator boundary, so ``claude-haiku-4-5-20251001`` uses the ``claude-haiku-4-5`` price and
``gpt-5.4-mini`` doesn't fall back to ``gpt-5.4``. Among rows for that model, the one with the
latest ``effective_from`` not after the usage time applies. Usage from before a model's first
price uses that first price (backfill), so adding a price prices the history that waited for it;
a later price change never rewrites past usage.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol

QUANTUM = Decimal("0.0000000001")  # 1e-10 USD
MILLION = Decimal(1_000_000)
SEPARATORS = ("-", "@", ":", "/", ".", "_")


class PriceRow(Protocol):
    id: str
    provider: str
    model: str
    input_per_mtok: Decimal
    output_per_mtok: Decimal
    effective_from: datetime


def normalise(name: str) -> str:
    return name.strip().lower()


def cost_usd(input_tokens: int, output_tokens: int, price: PriceRow) -> Decimal:
    raw = (
        Decimal(input_tokens) * Decimal(price.input_per_mtok)
        + Decimal(output_tokens) * Decimal(price.output_per_mtok)
    ) / MILLION
    return raw.quantize(QUANTUM, rounding=ROUND_HALF_UP)


def _model_matches(priced: str, reported: str) -> bool:
    if priced == reported:
        return True
    return reported.startswith(priced) and reported[len(priced)] in SEPARATORS


def find_price(
    rows: Iterable[PriceRow], provider: str, model: str, at: datetime
) -> PriceRow | None:
    """The price that applies to ``provider``/``model`` at time ``at`` (None: unpriced)."""
    provider, model = normalise(provider), normalise(model)
    candidates = [r for r in rows if r.provider == provider and _model_matches(r.model, model)]
    if not candidates:
        return None
    exact = [r for r in candidates if r.model == model]
    pool = exact or [r for r in candidates if len(r.model) == max(len(c.model) for c in candidates)]
    in_force = [r for r in pool if r.effective_from <= at]
    if in_force:
        return max(in_force, key=lambda r: r.effective_from)
    return min(pool, key=lambda r: r.effective_from)  # before the first price: backfill


@dataclass(frozen=True)
class StarterPrice:
    provider: str
    model: str
    input_per_mtok: Decimal
    output_per_mtok: Decimal
    source: str


# Starter prices for a few widely used models, standard (non-batch, non-cached, short
# context) rates, as listed on the providers' pricing pages on 2026-12-21. Prices change:
# admins load these with one click and must check them against the provider. They are never
# applied unless an admin adds them (POST /v1/costs/pricing/starter).
STARTER_PRICES_AS_OF = datetime(2026, 12, 21, tzinfo=UTC)
STARTER_PRICES: tuple[StarterPrice, ...] = (
    StarterPrice("openai", "gpt-5.5", Decimal("5.00"), Decimal("30.00"),
                 "https://openai.com/api/pricing/"),
    StarterPrice("openai", "gpt-5.4", Decimal("2.50"), Decimal("15.00"),
                 "https://openai.com/api/pricing/"),
    StarterPrice("openai", "gpt-5.4-mini", Decimal("0.75"), Decimal("4.50"),
                 "https://openai.com/api/pricing/"),
    StarterPrice("anthropic", "claude-fable-5", Decimal("10.00"), Decimal("50.00"),
                 "https://platform.claude.com/docs/en/about-claude/pricing"),
    StarterPrice("anthropic", "claude-sonnet-5", Decimal("2.00"), Decimal("10.00"),
                 "https://platform.claude.com/docs/en/about-claude/pricing"),
    StarterPrice("anthropic", "claude-haiku-4-5", Decimal("1.00"), Decimal("5.00"),
                 "https://platform.claude.com/docs/en/about-claude/pricing"),
)  # fmt: skip


# Providers recognised from a governed api_call's host (15.5).
PROVIDER_HOSTS = {
    "api.openai.com": "openai",
    "api.anthropic.com": "anthropic",
    "generativelanguage.googleapis.com": "google",
    "api.mistral.ai": "mistral",
}


def usage_from_response(host: str, body: object) -> tuple[str, str, int, int] | None:
    """(provider, model, input, output) from an LLM API response body, if it reports usage.

    Understands the OpenAI shape (``usage.prompt_tokens``/``completion_tokens`` or
    ``input_tokens``/``output_tokens``) and the Anthropic shape
    (``usage.input_tokens``/``output_tokens``). Anything else returns None.
    """
    provider = PROVIDER_HOSTS.get(host.lower())
    if provider is None or not isinstance(body, dict):
        return None
    usage, model = body.get("usage"), body.get("model")
    if not isinstance(usage, dict) or not isinstance(model, str) or not model:
        return None

    def count(*keys: str) -> int | None:
        for key in keys:
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
        return None

    inp = count("input_tokens", "prompt_tokens")
    out = count("output_tokens", "completion_tokens")
    if inp is None or out is None:
        return None
    return provider, normalise(model)[:128], inp, out
