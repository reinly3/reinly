"""The decision table as a pure function (02-request-lifecycle.md §2; no I/O, easy to test)."""

from __future__ import annotations

from dataclasses import dataclass

from reinly_server.actions.evaluation import Category, Outcome
from reinly_server.risk.engine import CATEGORY_ORDER, combine

POLICY_EFFECTS = frozenset({"deny", "approval", "allow"})
ADVISORY_LIMITS = frozenset({"LOW", "MEDIUM", "HIGH"})


@dataclass(frozen=True)
class Verdict:
    outcome: Outcome
    category: Category
    reason_code: str | None


def decide(
    *,
    agent_active: bool,
    policy_effect: str,
    policy_reason: str | None,
    policy_category: str,
    risk_category: str,
    enforcement_mode: str,
    max_advisory_category: str,
    global_stop: bool = False,
) -> Verdict:
    """The decision table as a pure function. Unknown inputs deny (fail closed)."""
    if global_stop:  # row 1: the tenant's global kill switch (Phase 11)
        return Verdict("deny", "PROHIBITED", "KILL_SWITCH_ACTIVE")
    if not agent_active:
        return Verdict("deny", "PROHIBITED", "AGENT_SUSPENDED")
    if policy_effect not in POLICY_EFFECTS:
        return Verdict("deny", "PROHIBITED", "GOVERNANCE_ERROR")
    if policy_effect == "deny":
        return Verdict("deny", "PROHIBITED", policy_reason or "POLICY_DENIED")
    category = combine(policy_effect, policy_category, risk_category)
    if category == "PROHIBITED":  # unknown category reached combine()
        return Verdict("deny", "PROHIBITED", "GOVERNANCE_ERROR")
    if enforcement_mode not in ("gateway", "advisory"):
        return Verdict("deny", "PROHIBITED", "GOVERNANCE_ERROR")
    if enforcement_mode == "advisory":
        limit = max_advisory_category if max_advisory_category in ADVISORY_LIMITS else "LOW"
        if CATEGORY_ORDER[category] > CATEGORY_ORDER[limit]:
            return Verdict("deny", _category(category), "GATEWAY_MODE_REQUIRED")
    if category == "HIGH":
        return Verdict("require_flagged_approval", "HIGH", None)
    if category == "MEDIUM":
        return Verdict("require_approval", "MEDIUM", None)
    return Verdict("allow", "LOW", None)


def _category(value: str) -> Category:
    if value == "LOW":
        return "LOW"
    if value == "MEDIUM":
        return "MEDIUM"
    if value == "HIGH":
        return "HIGH"
    return "PROHIBITED"
