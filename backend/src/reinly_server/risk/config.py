"""Risk configuration: loading and validation (7.2.1, 7.2.3, 7.2.6).

The format is docs/architecture/risk/default-weights.yaml (``kind: RiskConfig``). A
configuration is validated completely before it is stored or used, so the scorer never
meets a rule it can't evaluate. Validation errors are collected (not first-error-wins)
so an admin sees everything wrong at once.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Any, TypeGuard

import yaml

from reinly_server.risk.features import FEATURE_NAMES

ACTION_TYPES = (
    "file_read", "file_write", "file_modify", "file_delete", "terminal_exec", "db_query",
    "db_write", "api_call", "git_commit", "git_push", "other",
)  # fmt: skip
OPS = ("equals", "gte", "gt", "lte", "lt", "in")
NUMERIC_OPS = frozenset({"gte", "gt", "lte", "lt"})
MAX_RULES = 500


@dataclass(frozen=True)
class Rule:
    id: str
    group: str
    feature: str
    op: str
    operand: Any
    points: int

    def fires(self, value: Any) -> bool:
        """Never raises: a value of the wrong type simply doesn't match."""
        operand = self.operand
        if self.op == "equals":
            if _is_number(value) and _is_number(operand):
                return bool(value == operand)
            return type(value) is type(operand) and bool(value == operand)  # True != 1
        if self.op == "in":
            return value in operand
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        if self.op == "gte":
            return bool(value >= operand)
        if self.op == "gt":
            return bool(value > operand)
        if self.op == "lte":
            return bool(value <= operand)
        return bool(value < operand)


@dataclass(frozen=True)
class Floor:
    rule: str
    min_score: int


@dataclass(frozen=True)
class RiskConfig:
    version: int
    medium: int
    high: int
    base_by_type: dict[str, int]
    group_caps: dict[str, int]
    rules: tuple[Rule, ...]
    floors: tuple[Floor, ...]
    content: dict[str, Any]

    def category(self, score: int) -> str:
        if score < self.medium:
            return "LOW"
        return "MEDIUM" if score < self.high else "HIGH"


class RiskConfigError(ValueError):
    def __init__(self, errors: list[dict[str, str]]) -> None:
        super().__init__("; ".join(f"{e['pointer'] or '/'}: {e['message']}" for e in errors))
        self.errors = errors


def _is_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_config(content: Any, *, version: int | None = None) -> RiskConfig:
    """Validate a RiskConfig document; raises :class:`RiskConfigError` listing every problem."""
    errors: list[dict[str, str]] = []

    def err(path: str, message: str) -> None:
        """``path`` is dotted (spec.rules.3); stored as a JSON Pointer into the document."""
        pointer = "" if path == "$" else "/" + path.replace(".", "/")
        errors.append({"pointer": pointer, "message": message})

    if not isinstance(content, dict):
        raise RiskConfigError([{"pointer": "", "message": "must be a mapping"}])
    if content.get("apiVersion") != "reinly.dev/v1":
        err("apiVersion", "must be reinly.dev/v1")
    if content.get("kind") != "RiskConfig":
        err("kind", "must be RiskConfig")
    unknown_top = set(content) - {"apiVersion", "kind", "metadata", "spec"}
    if unknown_top:
        err("$", f"unknown keys {sorted(unknown_top)}")
    spec = content.get("spec")
    if not isinstance(spec, dict):
        err("spec", "must be a mapping")
        raise RiskConfigError(errors)
    unknown = set(spec) - {"thresholds", "base_by_type", "group_caps", "rules", "floors"}
    if unknown:
        err("spec", f"unknown keys {sorted(unknown)}")

    # thresholds -------------------------------------------------------------
    thresholds = spec.get("thresholds")
    medium = high = 0
    if not isinstance(thresholds, dict) or set(thresholds) != {"medium", "high"}:
        err("spec.thresholds", "must have exactly medium and high")
    else:
        medium, high = thresholds["medium"], thresholds["high"]
        if not (_is_int(medium) and _is_int(high) and 0 < medium < high <= 100):
            err("spec.thresholds", "need integers with 0 < medium < high <= 100")

    # base points --------------------------------------------------------------
    base = spec.get("base_by_type")
    if not isinstance(base, dict):
        err("spec.base_by_type", "must be a mapping")
        base = {}
    missing = [t for t in ACTION_TYPES if t not in base]
    if missing:
        err("spec.base_by_type", f"missing action types {missing}")
    for key, value in base.items():
        if key not in ACTION_TYPES:
            err(f"spec.base_by_type.{key}", "unknown action type")
        elif not (_is_int(value) and 0 <= value <= 100):
            err(f"spec.base_by_type.{key}", "must be an integer 0-100")

    # groups -------------------------------------------------------------------
    caps = spec.get("group_caps")
    if not isinstance(caps, dict) or not caps:
        err("spec.group_caps", "must be a non-empty mapping")
        caps = {}
    for key, value in caps.items():
        if not (_is_int(value) and 0 <= value <= 100):
            err(f"spec.group_caps.{key}", "must be an integer 0-100")

    # rules ----------------------------------------------------------------------
    raw_rules = spec.get("rules")
    rules: list[Rule] = []
    if not isinstance(raw_rules, list):
        err("spec.rules", "must be a list")
        raw_rules = []
    if len(raw_rules) > MAX_RULES:
        err("spec.rules", f"at most {MAX_RULES} rules")
    seen: set[str] = set()
    for i, raw in enumerate(raw_rules):
        path = f"spec.rules.{i}"
        if not isinstance(raw, dict):
            err(path, "must be a mapping")
            continue
        ops = [op for op in OPS if op in raw]
        extra = set(raw) - {"id", "group", "feature", "points", *OPS}
        rule_id = raw.get("id")
        if not isinstance(rule_id, str) or not rule_id:
            err(path, "id is required")
            continue
        if rule_id in seen:
            err(path, f"duplicate rule id {rule_id!r}")
        seen.add(rule_id)
        if extra:
            err(path, f"rule {rule_id}: unknown keys {sorted(extra)}")
        if raw.get("group") not in caps:
            err(path, f"rule {rule_id}: group {raw.get('group')!r} has no entry in group_caps")
        if raw.get("feature") not in FEATURE_NAMES:
            err(path, f"rule {rule_id}: unknown feature {raw.get('feature')!r}")
        if len(ops) != 1:
            err(path, f"rule {rule_id}: needs exactly one of {list(OPS)}")
            continue
        op, operand = ops[0], raw[ops[0]]
        if op in NUMERIC_OPS and not _is_number(operand):
            err(path, f"{op} needs a number")
        if op == "in" and not isinstance(operand, list):
            err(path, "in needs a list")
        if op == "equals" and not isinstance(operand, (str, int, float, bool)):
            err(path, "equals needs a scalar")
        points = raw.get("points")
        if not (_is_int(points) and -100 <= points <= 100):
            err(path, f"rule {rule_id}: points must be an integer -100..100")
            continue
        rules.append(
            Rule(rule_id, str(raw.get("group")), str(raw.get("feature")), op, operand, points)
        )

    # floors ---------------------------------------------------------------------
    raw_floors = spec.get("floors", [])
    floors: list[Floor] = []
    if not isinstance(raw_floors, list):
        err("spec.floors", "must be a list")
        raw_floors = []
    for i, raw in enumerate(raw_floors):
        path = f"spec.floors.{i}"
        if not isinstance(raw, dict) or set(raw) != {"rule", "min_score"}:
            err(path, "needs exactly rule and min_score")
            continue
        if raw["rule"] not in seen:
            err(path, f"unknown rule {raw['rule']!r}")
        if not (_is_int(raw["min_score"]) and 0 <= raw["min_score"] <= 100):
            err(path, "min_score must be an integer 0-100")
            continue
        floors.append(Floor(str(raw["rule"]), raw["min_score"]))

    if errors:
        raise RiskConfigError(errors)
    metadata = content.get("metadata") or {}
    number = version if version is not None else int(metadata.get("version", 1) or 1)
    return RiskConfig(
        version=number,
        medium=medium,
        high=high,
        base_by_type={k: int(v) for k, v in base.items()},
        group_caps={k: int(v) for k, v in caps.items()},
        rules=tuple(rules),
        floors=tuple(floors),
        content=content,
    )


def default_config_text() -> str:
    return (resources.files("reinly_server.risk") / "default-weights.yaml").read_text("utf-8")


@cache
def default_content() -> dict[str, Any]:
    loaded = yaml.safe_load(default_config_text())
    assert isinstance(loaded, dict)  # noqa: S101 - packaged file, checked by tests
    return loaded


def default_config() -> RiskConfig:
    return parse_config(default_content(), version=1)
