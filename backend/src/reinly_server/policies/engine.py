"""Policy evaluation (6.3.1-6.3.3, 08-policy-language.md §5).

    applicable = policies whose scope is empty or matches the agent (id, role, team root)
    matches    = rules of applicable policies whose action types and match block fit
    enforced   = matches of policies with enforcement = enforce (dry_run ones are recorded)

    any enforced deny               -> DENY      (POLICY_DENIED)          deny overrides
    any enforced require_approval   -> APPROVAL  (strictest options merged)
    role permission or allow rule   -> ALLOW     (risk decides LOW/MEDIUM/HIGH, Phase 7)
    otherwise                       -> DENY      (NO_PERMISSION)          default deny

Multi-agent rules (05-multi-agent-identity.md):

* a child's permissions are the intersection with its ancestors' (permission is checked
  for the agent **and** each ancestor);
* the delegation chain can only remove permissions: the action is evaluated for each agent
  in the chain too, and the strictest outcome wins.

A policy violation is final whatever the risk score (6.3.3): DENY results always carry
category ``PROHIBITED``. Any error while evaluating raises; the caller blocks the action.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from reinly_server.actions.shell import normalised_commands
from reinly_server.policies.matching import (
    LabelLookup,
    command_text,
    glob_matches,
    no_labels,
    regex_matches,
    sql_statement_kinds,
    type_matches,
    verb_of,
)

Effect = Literal["deny", "approval", "allow"]
_STRICTNESS = {"allow": 0, "approval": 1, "deny": 2}


@dataclass(frozen=True)
class AgentContext:
    """What the engine needs to know about one agent."""

    agent_id: str
    roles: tuple[str, ...]
    root_id: str
    enforcement_mode: str
    ancestors: tuple[AgentContext, ...] = ()  # parent first, root last


@dataclass(frozen=True)
class ActionInput:
    type: str
    resource: str
    parameters: dict[str, Any]


@dataclass
class ApprovalOptions:
    flagged: bool = False
    min_approvers: int = 1
    ttl_minutes: int = 30
    forbid_owner_approval: bool = False

    def merge(self, other: dict[str, Any]) -> None:
        """Strictest value of each field wins (08 §4)."""
        self.flagged = self.flagged or bool(other.get("flagged", False))
        self.min_approvers = max(self.min_approvers, int(other.get("min_approvers", 1)))
        self.ttl_minutes = min(self.ttl_minutes, int(other.get("ttl_minutes", 30)))
        self.forbid_owner_approval = self.forbid_owner_approval or bool(
            other.get("forbid_owner_approval", False)
        )


@dataclass(frozen=True)
class MatchedRule:
    policy: str
    policy_version: int
    rule_id: str
    effect: str
    enforcement: str
    priority: int
    message: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "policy": self.policy,
            "policy_version": self.policy_version,
            "rule_id": self.rule_id,
            "effect": self.effect,
            "enforcement": self.enforcement,
        }


@dataclass
class PolicyResult:
    effect: Effect
    reason_code: str | None = None
    message: str | None = None
    deciding_rule: MatchedRule | None = None
    matched: list[MatchedRule] = field(default_factory=list)
    approval: ApprovalOptions | None = None
    outside_agent_roles: bool = False
    policy_set_version: int | None = None

    @property
    def category_floor(self) -> str:
        """The lowest category the policy result allows: risk can only raise it (Phase 8)."""
        if self.effect == "deny":
            return "PROHIBITED"
        if self.effect == "approval":
            return "HIGH" if self.approval and self.approval.flagged else "MEDIUM"
        return "LOW"

    @property
    def enforced(self) -> list[MatchedRule]:
        return [m for m in self.matched if m.enforcement == "enforce"]

    @property
    def dry_run(self) -> list[MatchedRule]:
        return [m for m in self.matched if m.enforcement == "dry_run"]


@dataclass(frozen=True)
class _Rule:
    order: int  # position in the set: (priority, policy, rule order) decides "first match"
    policy: str
    version: int
    priority: int
    enforcement: str
    scope: dict[str, list[str]]
    rule: dict[str, Any]


class CompiledPolicySet:
    """One tenant's policy set version, indexed for fast evaluation (6.3.4)."""

    def __init__(
        self,
        documents: list[tuple[dict[str, Any], int]],
        *,
        version: int | None = None,
    ) -> None:
        """``documents`` = (content, document version) pairs."""
        self.version = version
        self.roles: dict[str, list[dict[str, Any]]] = {}
        self._by_type: dict[str, list[_Rule]] = {}
        self._wildcard: list[_Rule] = []
        policies = [(c, v) for c, v in documents if c["kind"] == "Policy"]
        for content, _ in documents:
            if content["kind"] == "Role":
                self.roles[content["metadata"]["name"]] = content["spec"]["permissions"]
        policies.sort(
            key=lambda cv: (-int(cv[0]["spec"].get("priority", 100)), cv[0]["metadata"]["name"])
        )
        order = 0
        for content, doc_version in policies:
            spec = content["spec"]
            for rule in spec["rules"]:
                order += 1
                compiled = _Rule(
                    order=order,
                    policy=content["metadata"]["name"],
                    version=doc_version,
                    priority=int(spec.get("priority", 100)),
                    enforcement=spec.get("enforcement", "enforce"),
                    scope=spec.get("scope") or {},
                    rule=rule,
                )
                exact = [a for a in rule["actions"] if "*" not in a]
                if len(exact) == len(rule["actions"]):
                    for action_type in exact:
                        self._by_type.setdefault(action_type, []).append(compiled)
                else:
                    self._wildcard.append(compiled)

    def rules_for(self, action_type: str) -> list[_Rule]:
        rules = self._by_type.get(action_type, []) + [
            r for r in self._wildcard if type_matches(r.rule["actions"], action_type)
        ]
        return sorted(rules, key=lambda r: r.order)

    # ------------------------------------------------------------------ evaluation

    def evaluate(
        self,
        agent: AgentContext,
        action: ActionInput,
        *,
        labels: LabelLookup = no_labels,
        delegation_chain: tuple[AgentContext, ...] = (),
    ) -> PolicyResult:
        environment, sensitivity = labels(action.resource)
        results = [self._evaluate_one(agent, action, environment, sensitivity)]
        results += [
            self._evaluate_one(other, action, environment, sensitivity)
            for other in delegation_chain
            if other.agent_id != agent.agent_id
        ]
        final = max(results, key=lambda r: _STRICTNESS[r.effect])
        if final.effect == "approval":
            merged = ApprovalOptions()
            for r in results:
                if r.approval is not None:
                    merged.merge(vars(r.approval))
            final.approval = merged
            final.outside_agent_roles = any(r.outside_agent_roles for r in results)
        unique: dict[tuple[str, str], MatchedRule] = {}
        for r in results:
            for m in r.matched:
                unique.setdefault((m.policy, m.rule_id), m)
        final.matched = list(unique.values())
        final.policy_set_version = self.version
        return final

    def _applies(self, scope: dict[str, list[str]], agent: AgentContext) -> bool:
        if not scope or not any(scope.get(k) for k in ("agents", "roles", "teams")):
            return True
        return (
            agent.agent_id in scope.get("agents", [])
            or bool(set(agent.roles) & set(scope.get("roles", [])))
            or agent.root_id in scope.get("teams", [])
        )

    @staticmethod
    def _command_matches(rule: dict[str, Any], patterns: list[str], params: dict[str, Any]) -> bool:
        """Raw command text; deny and approval rules also see the normalised commands.

        Agents write the command, so a deny pattern must not be dodged by ``/bin/rm``, a
        newline, quotes or ``sh -c`` (actions/shell.py, ADR-0008). Allow rules match the
        raw text only, so normalising can never widen what is allowed.
        """
        text = command_text(params)
        if regex_matches(patterns, text):
            return True
        if rule["effect"] == "allow":
            return False
        return any(regex_matches(patterns, line) for line in normalised_commands(text))

    def _rule_matches(
        self,
        rule: dict[str, Any],
        agent: AgentContext,
        action: ActionInput,
        environment: str | None,
        sensitivity: str,
    ) -> bool:
        m = rule.get("match") or {}
        params = action.parameters
        if "resources" in m and not glob_matches(m["resources"], action.resource):
            return False
        if glob_matches(m.get("exclude_resources", []), action.resource):
            return False
        if "commands" in m and not self._command_matches(rule, m["commands"], params):
            return False
        if "sql" in m and not regex_matches(m["sql"], str(params.get("sql", ""))):
            return False
        if "sql_statements" in m and not (
            sql_statement_kinds(str(params.get("sql", ""))) & set(m["sql_statements"])
        ):
            return False
        if "methods" in m and params.get("method") not in m["methods"]:
            return False
        if "parameters" in m and any(params.get(k) != v for k, v in m["parameters"].items()):
            return False
        if "environments" in m and environment not in m["environments"]:
            return False
        if "sensitivity" in m and sensitivity not in m["sensitivity"]:
            return False
        return not (
            "enforcement_modes" in m and agent.enforcement_mode not in m["enforcement_modes"]
        )

    def _matches_for(
        self, agent: AgentContext, action: ActionInput, environment: str | None, sensitivity: str
    ) -> list[tuple[_Rule, MatchedRule]]:
        found = []
        for compiled in self.rules_for(action.type):
            if not self._applies(compiled.scope, agent):
                continue
            if not self._rule_matches(compiled.rule, agent, action, environment, sensitivity):
                continue
            found.append(
                (
                    compiled,
                    MatchedRule(
                        policy=compiled.policy,
                        policy_version=compiled.version,
                        rule_id=compiled.rule["id"],
                        effect=compiled.rule["effect"],
                        enforcement=compiled.enforcement,
                        priority=compiled.priority,
                        message=compiled.rule.get("message"),
                    ),
                )
            )
        return found

    def role_permits(self, agent: AgentContext, verb: str, resource: str) -> bool:
        return any(
            verb in permission["verbs"] and glob_matches(permission["resources"], resource)
            for role in agent.roles
            for permission in self.roles.get(role, [])
        )

    def _permitted(
        self, agent: AgentContext, action: ActionInput, environment: str | None, sensitivity: str
    ) -> bool:
        """Role permission or an enforced allow rule, for the agent and every ancestor."""
        verb = verb_of(action.type, action.parameters)
        for principal in (agent, *agent.ancestors):
            allowed_by_rule = any(
                c.enforcement == "enforce" and c.rule["effect"] == "allow"
                for c, _ in self._matches_for(principal, action, environment, sensitivity)
            )
            if not (allowed_by_rule or self.role_permits(principal, verb, action.resource)):
                return False
        return True

    def _evaluate_one(
        self, agent: AgentContext, action: ActionInput, environment: str | None, sensitivity: str
    ) -> PolicyResult:
        pairs = self._matches_for(agent, action, environment, sensitivity)
        matched = [m for _, m in pairs]
        enforced = [(c, m) for c, m in pairs if c.enforcement == "enforce"]
        denies = [m for c, m in enforced if c.rule["effect"] == "deny"]
        if denies:
            first = denies[0]
            return PolicyResult(
                "deny", "POLICY_DENIED", first.message, first, matched, policy_set_version=None
            )
        approvals = [(c, m) for c, m in enforced if c.rule["effect"] == "require_approval"]
        if approvals:
            options = ApprovalOptions()
            for c, _ in approvals:
                options.merge(c.rule.get("approval") or {})
            first = approvals[0][1]
            return PolicyResult(
                "approval",
                None,
                first.message,
                first,
                matched,
                approval=options,
                outside_agent_roles=not self._permitted(agent, action, environment, sensitivity),
            )
        if not self._permitted(agent, action, environment, sensitivity):
            return PolicyResult(
                "deny",
                "NO_PERMISSION",
                "The agent's roles don't allow this action.",
                None,
                matched,
            )
        return PolicyResult("allow", None, None, None, matched)
