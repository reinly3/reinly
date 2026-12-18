"""Policy validation and lint (6.2.3, 08-policy-language.md §6).

Errors (the set can't be saved): schema violations (``documents.py``), regexes outside RE2
and roles named in scopes that don't exist.

Warnings (saved, but shown to the author):

* ``SHADOWED_RULE``: an allow/approval rule that a deny always overrides (the deny applies
  to everyone, covers the same action types and has no narrower match).
* ``UNUSED_VERB``: a role grants a verb no action type uses on that resource kind.
* ``EMPTY_SCOPE``: a scope names agents that don't exist (those entries never match).
* ``BROAD_ALLOW``: an allow rule for every action type with no match.
* ``DRY_RUN_ACTIVE``: the policy is observed, not enforced.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from reinly_server.policies.documents import DocumentError
from reinly_server.policies.matching import InvalidPatternError, compile_regex, type_matches

# Which verbs can ever apply to which resource kind (08 §3).
VERBS_BY_KIND = {
    "file": {"read", "write", "modify", "delete"},
    "terminal": {"execute"},
    "database": {"read", "write"},
    "http": {"read", "write"},
    "git": {"write", "execute"},
    "other": {"execute"},
}
ALL_TYPES = (
    "file_read", "file_write", "file_modify", "file_delete", "terminal_exec", "db_query",
    "db_write", "api_call", "git_commit", "git_push", "other",
)  # fmt: skip


@dataclass
class LintWarning:
    document: str
    code: str
    message: str
    rule_id: str | None = None

    def as_dict(self) -> dict[str, str]:
        out = {"document": self.document, "code": self.code, "message": self.message}
        if self.rule_id:
            out["rule_id"] = self.rule_id
        return out


def _kind_of(pattern: str) -> str | None:
    if pattern == "**":
        return None
    return pattern.split(":", 1)[0]


def _types(rule: dict[str, Any]) -> set[str]:
    return {t for t in ALL_TYPES if type_matches(rule["actions"], t)}


def lint(
    documents: Iterable[dict[str, Any]], *, known_agent_ids: set[str] | None = None
) -> tuple[list[DocumentError], list[LintWarning]]:
    docs = list(documents)
    errors: list[DocumentError] = []
    warnings: list[LintWarning] = []
    role_names = {d["metadata"]["name"] for d in docs if d["kind"] == "Role"}
    global_denies: list[tuple[str, dict[str, Any]]] = []

    for doc in docs:
        name = doc["metadata"]["name"]
        if doc["kind"] == "Role":
            for i, permission in enumerate(doc["spec"]["permissions"]):
                for pattern in permission["resources"]:
                    kind = _kind_of(pattern)
                    if kind is None:
                        continue
                    unused = set(permission["verbs"]) - VERBS_BY_KIND.get(kind, set())
                    if unused:
                        warnings.append(
                            LintWarning(
                                name,
                                "UNUSED_VERB",
                                f"permission {i + 1}: {', '.join(sorted(unused))} never applies"
                                f" to {kind} resources ({pattern})",
                            )
                        )
            continue

        spec = doc["spec"]
        scope = spec.get("scope") or {}
        if spec.get("enforcement") == "dry_run":
            warnings.append(
                LintWarning(name, "DRY_RUN_ACTIVE", "policy is in dry_run: matches are only logged")
            )
        missing_roles = sorted(set(scope.get("roles", [])) - role_names)
        if missing_roles:
            errors.append(
                DocumentError(
                    name, f"unknown roles in scope: {', '.join(missing_roles)}", "/spec/scope/roles"
                )
            )
        if known_agent_ids is not None:
            named = scope.get("agents", []) + scope.get("teams", [])
            unknown = sorted(a for a in named if a not in known_agent_ids)
            if unknown:
                warnings.append(
                    LintWarning(
                        name, "EMPTY_SCOPE", f"scope names unknown agents: {', '.join(unknown)}"
                    )
                )
        for r_index, rule in enumerate(spec["rules"]):
            match = rule.get("match") or {}
            for key in ("commands", "sql"):
                for p_index, pattern in enumerate(match.get(key, [])):
                    try:
                        compile_regex(pattern)
                    except InvalidPatternError as exc:
                        errors.append(
                            DocumentError(
                                name,
                                f"rule {rule['id']}: invalid regex: {exc}",
                                f"/spec/rules/{r_index}/match/{key}/{p_index}",
                            )
                        )
            if rule["effect"] == "allow" and "*" in rule["actions"] and not match:
                warnings.append(
                    LintWarning(
                        name,
                        "BROAD_ALLOW",
                        "allows every action type on every resource",
                        rule["id"],
                    )
                )
            if (
                rule["effect"] == "deny"
                and not any(scope.get(k) for k in ("agents", "roles", "teams"))
                and spec.get("enforcement", "enforce") == "enforce"
            ):
                global_denies.append((name, rule))

    for doc in docs:
        if doc["kind"] != "Policy":
            continue
        for rule in doc["spec"]["rules"]:
            if rule["effect"] == "deny":
                continue
            for deny_policy, deny in global_denies:
                if _covers(deny, rule):
                    warnings.append(
                        LintWarning(
                            doc["metadata"]["name"],
                            "SHADOWED_RULE",
                            f"always overridden by deny rule {deny['id']} in {deny_policy}",
                            rule["id"],
                        )
                    )
                    break
    return errors, warnings


def _covers(deny: dict[str, Any], rule: dict[str, Any]) -> bool:
    """Conservative: the deny matches at least everything the rule can match."""
    if not _types(rule) <= _types(deny):
        return False
    deny_match, rule_match = deny.get("match") or {}, rule.get("match") or {}
    if not deny_match:
        return True
    return deny_match == rule_match
