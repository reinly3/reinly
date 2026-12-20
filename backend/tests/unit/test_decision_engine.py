"""Decision table (8.2, 8.3, 8.5, 8.7) and fuzzed edge cases (8.8)."""

from __future__ import annotations

import itertools
import random
import string

import pytest

from reinly_server.decision.table import Verdict, decide

ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "PROHIBITED": 3}
FLOOR = {"deny": "PROHIBITED", "allow": "LOW"}  # approval: MEDIUM, or HIGH when flagged


def oracle(
    active: bool, effect: str, reason: str | None, floor: str, risk: str, mode: str, limit: str
) -> Verdict:
    """02-request-lifecycle.md §2, written out row by row (independently of the engine)."""
    if not active:  # row 1
        return Verdict("deny", "PROHIBITED", "AGENT_SUSPENDED")
    if effect == "deny":  # rows 2-3
        return Verdict("deny", "PROHIBITED", reason or "POLICY_DENIED")
    category = max(floor, risk, key=ORDER.__getitem__)
    if mode == "advisory" and ORDER[category] > ORDER[limit]:  # row 5
        return Verdict("deny", category, "GATEWAY_MODE_REQUIRED")  # type: ignore[arg-type]
    if category == "HIGH":  # row 6
        return Verdict("require_flagged_approval", "HIGH", None)
    if category == "MEDIUM":  # row 7
        return Verdict("require_approval", "MEDIUM", None)
    return Verdict("allow", "LOW", None)  # row 8


POLICY_CASES = [
    ("deny", "POLICY_DENIED", "PROHIBITED"),
    ("deny", "NO_PERMISSION", "PROHIBITED"),
    ("deny", "PROHIBITED_PATTERN", "PROHIBITED"),
    ("approval", None, "MEDIUM"),
    ("approval", None, "HIGH"),  # flagged rule
    ("allow", None, "LOW"),
]
COMBINATIONS = list(
    itertools.product(
        (True, False),
        POLICY_CASES,
        ("LOW", "MEDIUM", "HIGH"),
        ("gateway", "advisory"),
        ("LOW", "MEDIUM", "HIGH"),
    )
)


@pytest.mark.parametrize(("active", "policy", "risk", "mode", "limit"), COMBINATIONS)
def test_every_combination_follows_the_table(
    active: bool, policy: tuple[str, str | None, str], risk: str, mode: str, limit: str
) -> None:
    effect, reason, floor = policy
    got = decide(
        agent_active=active,
        policy_effect=effect,
        policy_reason=reason,
        policy_category=floor,
        risk_category=risk,
        enforcement_mode=mode,
        max_advisory_category=limit,
    )
    assert got == oracle(active, effect, reason, floor, risk, mode, limit)


def test_combination_count() -> None:
    assert len(COMBINATIONS) == 2 * 6 * 3 * 2 * 3


def test_policy_deny_beats_a_zero_score() -> None:
    verdict = decide(
        agent_active=True, policy_effect="deny", policy_reason="POLICY_DENIED",
        policy_category="PROHIBITED", risk_category="LOW", enforcement_mode="gateway",
        max_advisory_category="HIGH",
    )  # fmt: skip
    assert verdict == Verdict("deny", "PROHIBITED", "POLICY_DENIED")


def test_risk_alone_never_prohibits() -> None:
    for risk in ("LOW", "MEDIUM", "HIGH"):
        verdict = decide(
            agent_active=True, policy_effect="allow", policy_reason=None, policy_category="LOW",
            risk_category=risk, enforcement_mode="gateway", max_advisory_category="MEDIUM",
        )  # fmt: skip
        assert verdict.category != "PROHIBITED"


@pytest.mark.parametrize(
    "broken",
    [
        {"policy_effect": "maybe"},
        {"policy_effect": ""},
        {"risk_category": "CRITICAL"},
        {"risk_category": ""},
        {"policy_category": "low"},
        {"enforcement_mode": "yolo"},
    ],
)
def test_unknown_inputs_deny(broken: dict[str, str]) -> None:
    args = {
        "agent_active": True, "policy_effect": "allow", "policy_reason": None,
        "policy_category": "LOW", "risk_category": "LOW", "enforcement_mode": "gateway",
        "max_advisory_category": "MEDIUM",
    }  # fmt: skip
    args.update(broken)
    verdict = decide(**args)  # type: ignore[arg-type]
    assert (verdict.outcome, verdict.category) == ("deny", "PROHIBITED")
    assert verdict.reason_code == "GOVERNANCE_ERROR"


def test_unknown_advisory_limit_is_treated_as_low() -> None:
    verdict = decide(
        agent_active=True, policy_effect="allow", policy_reason=None, policy_category="LOW",
        risk_category="MEDIUM", enforcement_mode="advisory", max_advisory_category="EXTREME",
    )  # fmt: skip
    assert verdict == Verdict("deny", "MEDIUM", "GATEWAY_MODE_REQUIRED")


VALUES = {
    "policy_effect": ["deny", "approval", "allow", "", "ALLOW", "allowed", None],
    "policy_reason": [None, "POLICY_DENIED", "NO_PERMISSION", "", "x" * 300],
    "policy_category": ["LOW", "MEDIUM", "HIGH", "PROHIBITED", "", "low", None],
    "risk_category": ["LOW", "MEDIUM", "HIGH", "PROHIBITED", "", "None", None],
    "enforcement_mode": ["gateway", "advisory", "", "GATEWAY", None],
    "max_advisory_category": ["LOW", "MEDIUM", "HIGH", "PROHIBITED", "", None],
}


def _random_value(rng: random.Random, name: str) -> object:
    if rng.random() < 0.2:
        return "".join(rng.choice(string.printable) for _ in range(rng.randint(0, 12)))
    return rng.choice(VALUES[name])


def test_fuzzed_inputs_keep_the_invariants() -> None:
    rng = random.Random(20261219)  # noqa: S311 - fixed seed: failures are reproducible
    for _ in range(20_000):
        args = {name: _random_value(rng, name) for name in VALUES}
        active = rng.random() > 0.1
        verdict = decide(agent_active=active, **args)  # type: ignore[arg-type]
        known = (
            args["policy_effect"] in ("deny", "approval", "allow")
            and args["policy_category"] in ORDER
            and args["risk_category"] in ORDER
            and args["enforcement_mode"] in ("gateway", "advisory")
        )
        assert verdict.outcome in ("allow", "require_approval", "require_flagged_approval", "deny")
        assert verdict.category in ORDER
        # deny <=> PROHIBITED, except the advisory-limit case
        if verdict.reason_code != "GATEWAY_MODE_REQUIRED":
            assert (verdict.outcome == "deny") == (verdict.category == "PROHIBITED"), args
        if not active or args["policy_effect"] == "deny":
            assert (verdict.outcome, verdict.category) == ("deny", "PROHIBITED"), args
        if not known and active and args["policy_effect"] != "deny":
            assert verdict.outcome == "deny", args  # unknown never allows
        if verdict.outcome != "deny":
            # never below what policy or risk asked for
            assert ORDER[verdict.category] >= ORDER[str(args["policy_category"])], args
            assert ORDER[verdict.category] >= ORDER[str(args["risk_category"])], args
        if verdict.outcome == "allow":
            assert verdict.category == "LOW"


def test_global_kill_switch_beats_everything() -> None:
    """Phase 11, row 1: a global stop denies even an allowed LOW action."""
    for policy_effect, policy_category in (
        ("allow", "LOW"),
        ("approval", "HIGH"),
        ("deny", "PROHIBITED"),
    ):
        verdict = decide(
            agent_active=True, policy_effect=policy_effect, policy_reason=None,
            policy_category=policy_category, risk_category="LOW", enforcement_mode="gateway",
            max_advisory_category="HIGH", global_stop=True,
        )  # fmt: skip
        assert verdict == Verdict("deny", "PROHIBITED", "KILL_SWITCH_ACTIVE")
