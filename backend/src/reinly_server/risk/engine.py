"""Weighted rule scoring, categories and explanations (7.2.1-7.2.5, 7.2.10).

score = clamp(base_by_type[type] + sum over groups of min(cap, sum(points of fired rules)), 0, 100)
score = max(score, min_score of every fired floor rule)

The category comes from the thresholds. PROHIBITED never comes from the score: only a
policy deny produces it (:func:`combine`), and the score can only *raise* the policy's
category, never lower it (07 §4, NFR "policy overrides score").

:class:`RiskScorer` is the extension point for a future ML scorer (07 §8). The ML part
may only add a separately labelled, bounded adjustment; it can't lower a floor, can't
remove rule points and can't touch PROHIBITED. :func:`assess` enforces that, whatever
the scorer returns.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from reinly_server.risk.config import RiskConfig
from reinly_server.risk.features import Features, RiskContext, extract

CATEGORY_ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "PROHIBITED": 3}
ML_BOUND = 15


@dataclass(frozen=True)
class Assessment:
    score: int
    category: str
    explanation: dict[str, Any]
    fired: frozenset[str] = field(default_factory=frozenset)


def _clamp(value: int) -> int:
    return max(0, min(100, value))


def score_features(config: RiskConfig, action_type: str, features: Features) -> Assessment:
    """Pure scoring from already-extracted features (used directly by the worked examples)."""
    if action_type not in config.base_by_type:
        raise ValueError(f"no base points for action type {action_type!r}")  # fail closed
    base = config.base_by_type[action_type]
    groups: dict[str, list[dict[str, Any]]] = {}
    fired: set[str] = set()
    for rule in config.rules:
        feature = features.get(rule.feature)
        if feature is None or not rule.fires(feature.value):
            continue
        fired.add(rule.id)
        groups.setdefault(rule.group, []).append(
            {"id": rule.id, "points": rule.points, "evidence": feature.evidence}
        )
    group_out = []
    total = base
    for name, rules in groups.items():
        raw = sum(r["points"] for r in rules)
        cap = config.group_caps[name]
        points = min(cap, raw)
        total += points
        group_out.append({"group": name, "raw": raw, "cap": cap, "points": points, "rules": rules})
    score = _clamp(total)
    floors_out = []
    for floor in config.floors:
        if floor.rule in fired:
            applied = floor.min_score > score
            score = max(score, floor.min_score)
            floors_out.append(
                {"rule": floor.rule, "min_score": floor.min_score, "applied": applied}
            )
    category = config.category(score)
    explanation = {
        "available": True,
        "score": score,
        "category": category,
        "risk_config_version": config.version,
        "base": {"type": action_type, "points": base},
        "groups": group_out,
        "floors": floors_out,
        "features": {name: f.value for name, f in sorted(features.items())},
    }
    return Assessment(score, category, explanation, frozenset(fired))


class RiskScorer(Protocol):
    """Interface for scorers (7.2.10). The rule-based scorer is the only one in v1."""

    name: str

    def assess(
        self, context: RiskContext, features: Features, config: RiskConfig
    ) -> Assessment: ...


class RuleScorer:
    name = "rules"

    def assess(self, context: RiskContext, features: Features, config: RiskConfig) -> Assessment:
        return score_features(config, context.type, features)


class AdjustingScorer(Protocol):
    """A future ML model: returns a point adjustment and a label for the explanation."""

    name: str

    def adjustment(self, context: RiskContext, features: Features, base: Assessment) -> int: ...


def assess(
    context: RiskContext,
    config: RiskConfig,
    *,
    scorer: RiskScorer | None = None,
    adjuster: AdjustingScorer | None = None,
) -> Assessment:
    """Extract features and score. Any exception propagates: callers treat it as deny."""
    features = extract(context)
    result = (scorer or RuleScorer()).assess(context, features, config)
    if adjuster is None:
        return result
    raw = adjuster.adjustment(context, features, result)
    if not isinstance(raw, int) or isinstance(raw, bool):
        raise TypeError("ML adjustment must be an integer")  # fail closed
    delta = max(-ML_BOUND, min(ML_BOUND, raw))
    floor = max((f["min_score"] for f in result.explanation["floors"]), default=0)
    score = max(_clamp(result.score + delta), floor)
    category = config.category(score)
    explanation = dict(result.explanation)
    explanation.update(
        score=score,
        category=category,
        ml_adjustment={"scorer": adjuster.name, "requested": raw, "applied": score - result.score},
    )
    return Assessment(score, category, explanation, result.fired)


def combine(policy_effect: str, policy_category: str, risk_category: str) -> str:
    """Final category: policy deny = PROHIBITED; otherwise the higher of the two."""
    if policy_effect == "deny":
        return "PROHIBITED"
    if policy_category not in CATEGORY_ORDER or risk_category not in CATEGORY_ORDER:
        return "PROHIBITED"  # unknown state: fail closed
    return max(policy_category, risk_category, key=CATEGORY_ORDER.__getitem__)


def unavailable(reason: str) -> dict[str, Any]:
    """Explanation used when scoring failed; the decision is then a block."""
    return {"available": False, "error": reason}
