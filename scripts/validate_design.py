"""Validate the Phase 2 design artefacts so they stay consistent with each other.

Checks (all offline unless --db is given):
  1. JSON Schemas are valid (action, policy, events).
  2. Example actions: valid ones pass, invalid ones fail at the stated stage.
  3. Golden hash vectors reproduce with scripts/canonical_hash.py.
  4. Default policy pack documents validate; regexes compile; policy test cases pass
     with a reference evaluator that follows 08-policy-language.md §5.
  5. Risk worked examples reproduce from default-weights.yaml.
  6. Example events validate.
  7. OpenAPI: all $refs resolve, operationIds are unique, every operation declares
     security and responses, and every example validates against its schema.
  8. Enumerations agree across artefacts (action types, statuses, reason codes).
  9. With --db DSN: schema.sql + schema_checks.sql pass on a scratch PostgreSQL database.

Usage:
    python scripts/validate_design.py
    python scripts/validate_design.py --db postgresql://postgres@localhost:5432/postgres
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

ROOT = Path(__file__).resolve().parent.parent
ARCH = ROOT / "docs" / "architecture"
SCHEMAS = ARCH / "schemas"
EXAMPLES = SCHEMAS / "examples"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import canonical_hash as ch  # noqa: E402

failures: list[str] = []


def check(condition: bool, message: str) -> None:
    if not condition:
        failures.append(message)


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ registry


def build_registry() -> Registry:
    registry: Registry = Registry()
    for name in ("action.schema.json", "policy.schema.json", "events.schema.json"):
        contents = load_json(SCHEMAS / name)
        resource = Resource.from_contents(contents, default_specification=DRAFT202012)
        registry = registry.with_resource((SCHEMAS / name).as_uri(), resource)
        registry = registry.with_resource(contents["$id"], resource)
    openapi = yaml.safe_load((ARCH / "api" / "openapi.yaml").read_text(encoding="utf-8"))
    registry = registry.with_resource(
        (ARCH / "api" / "openapi.yaml").as_uri(),
        Resource.from_contents(openapi, default_specification=DRAFT202012),
    )
    return registry


def validator_for(schema: dict[str, Any], registry: Registry) -> Draft202012Validator:
    return Draft202012Validator(schema, registry=registry)


# ------------------------------------------------------------------ 1-3 actions


def check_schemas_and_actions(registry: Registry) -> None:
    for name in ("action.schema.json", "policy.schema.json", "events.schema.json"):
        try:
            Draft202012Validator.check_schema(load_json(SCHEMAS / name))
        except Exception as exc:
            failures.append(f"{name}: invalid JSON Schema: {exc}")

    action_v = validator_for({"$ref": (SCHEMAS / "action.schema.json").as_uri()}, registry)
    valid = load_json(EXAMPLES / "actions.valid.json")
    for ex in valid["examples"]:
        errors = list(action_v.iter_errors(ex["action"]))
        check(
            not errors, f"valid action {ex['name']} fails schema: {[e.message for e in errors][:3]}"
        )
    for ex in load_json(EXAMPLES / "actions.invalid.json")["examples"]:
        schema_ok = action_v.is_valid(ex["action"])
        if ex["stage"] == "schema":
            check(not schema_ok, f"invalid action {ex['name']} passed schema validation")
        else:
            check(
                schema_ok, f"invalid action {ex['name']} should pass schema and fail normalisation"
            )
            try:
                ch.normalise(ex["action"], valid["tenant_id"], valid["agent_id"])
                failures.append(f"invalid action {ex['name']} passed normalisation")
            except ch.NormalisationError:
                pass

    vectors = {v["name"]: v for v in load_json(EXAMPLES / "hash-vectors.json")["vectors"]}
    for ex in valid["examples"]:
        payload = ch.normalise(ex["action"], valid["tenant_id"], valid["agent_id"])
        vec = vectors.get(ex["name"])
        check(vec is not None, f"hash vector missing for {ex['name']}")
        if vec:
            check(ch.jcs(payload) == vec["jcs"], f"JCS mismatch for {ex['name']}")
            check(ch.action_hash(payload) == vec["action_hash"], f"hash mismatch for {ex['name']}")
        if "same_hash_as" in ex:
            other = next(e for e in valid["examples"] if e["name"] == ex["same_hash_as"])
            check(
                ch.action_hash(payload)
                == ch.action_hash(
                    ch.normalise(other["action"], valid["tenant_id"], valid["agent_id"])
                ),
                f"{ex['name']} should hash the same as {ex['same_hash_as']}",
            )


# ------------------------------------------------------------------ 4 policies

VERB_BY_TYPE = {
    "file_read": "read",
    "db_query": "read",
    "file_write": "write",
    "db_write": "write",
    "git_commit": "write",
    "file_modify": "modify",
    "file_delete": "delete",
    "terminal_exec": "execute",
    "git_push": "execute",
    "other": "execute",
}


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    out = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/:]*"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(f"^{out}$")


def resource_of(action: dict[str, Any]) -> str:
    t = action["target"]
    if t["kind"] == "file":
        return f"file:{t['root']}:{ch._normalise_relative_path(t['path'])}"
    if t["kind"] == "terminal":
        return f"terminal:{t['sandbox']}"
    if t["kind"] == "database":
        return f"database:{t['connection']}"
    if t["kind"] == "http":
        url = ch._normalise_url(t["url"]).split("?", 1)[0]
        return f"http:{url}"
    if t["kind"] == "git":
        return f"git:{t['repo']}:{action['parameters'].get('branch', '')}"
    return f"other:{t['resource']}"


def verb_of(action: dict[str, Any]) -> str:
    if action["type"] == "api_call":
        return "read" if action["parameters"]["method"] in ("GET", "HEAD", "OPTIONS") else "write"
    return VERB_BY_TYPE[action["type"]]


def command_text(params: dict[str, Any]) -> str:
    return (
        params["shell"] if "shell" in params else " ".join(shlex.quote(a) for a in params["argv"])
    )


def sql_statement_kinds(sql: str) -> set[str]:
    kinds = set()
    for stmt in sql.split(";"):
        words = stmt.strip().split()
        if words:
            kinds.add(words[0].upper())
    return kinds


def type_matches(patterns: list[str], action_type: str) -> bool:
    return any(
        p == "*" or p == action_type or (p.endswith("_*") and action_type.startswith(p[:-1]))
        for p in patterns
    )


def rule_matches(rule: dict[str, Any], action: dict[str, Any], ctx: dict[str, Any]) -> bool:
    if not type_matches(rule["actions"], action["type"]):
        return False
    m = rule.get("match", {})
    res = resource_of(action)
    params = action["parameters"]
    if "resources" in m and not any(glob_to_regex(p).match(res) for p in m["resources"]):
        return False
    if any(glob_to_regex(p).match(res) for p in m.get("exclude_resources", [])):
        return False
    if "commands" in m and not any(re.search(rx, command_text(params)) for rx in m["commands"]):
        return False
    if "sql" in m and not any(re.search(rx, params.get("sql", "")) for rx in m["sql"]):
        return False
    if "sql_statements" in m and not (
        sql_statement_kinds(params.get("sql", "")) & set(m["sql_statements"])
    ):
        return False
    if "methods" in m and params.get("method") not in m["methods"]:
        return False
    if "parameters" in m and any(params.get(k) != v for k, v in m["parameters"].items()):
        return False
    if "environments" in m and ctx.get("environment") not in m["environments"]:
        return False
    if "sensitivity" in m and ctx.get("sensitivity", "internal") not in m["sensitivity"]:
        return False
    return not ("enforcement_modes" in m and ctx["enforcement_mode"] not in m["enforcement_modes"])


def evaluate(
    docs: list[dict[str, Any]], action: dict[str, Any], ctx: dict[str, Any]
) -> dict[str, Any]:
    roles = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Role"}
    policies = [d for d in docs if d["kind"] == "Policy"]
    matches = []
    for p in sorted(policies, key=lambda d: -d["spec"].get("priority", 100)):
        scope = p["spec"].get("scope") or {}
        if scope and not (set(scope.get("roles", [])) & set(ctx["roles"])):
            continue
        if p["spec"].get("enforcement", "enforce") != "enforce":
            continue
        matches += [r for r in p["spec"]["rules"] if rule_matches(r, action, ctx)]
    denies = [r for r in matches if r["effect"] == "deny"]
    if denies:
        return {"result": "deny", "reason": "POLICY_DENIED", "rule": denies[0]["id"]}
    approvals = [r for r in matches if r["effect"] == "require_approval"]
    if approvals:
        flagged = any(r.get("approval", {}).get("flagged", False) for r in approvals)
        return {"result": "approval", "flagged": flagged, "rule": approvals[0]["id"]}
    res, verb = resource_of(action), verb_of(action)
    permitted = any(
        verb in perm["verbs"] and any(glob_to_regex(p).match(res) for p in perm["resources"])
        for role in ctx["roles"]
        if role in roles
        for perm in roles[role]["spec"]["permissions"]
    ) or any(r["effect"] == "allow" for r in matches)
    if not permitted:
        return {"result": "deny", "reason": "NO_PERMISSION", "rule": None}
    return {"result": "allow"}


def check_policies(registry: Registry) -> None:
    policy_v = validator_for({"$ref": (SCHEMAS / "policy.schema.json").as_uri()}, registry)
    docs = list(
        yaml.safe_load_all(
            (ARCH / "policies" / "default-policy-pack.yaml").read_text(encoding="utf-8")
        )
    )
    for d in docs:
        errors = list(policy_v.iter_errors(d))
        check(
            not errors,
            f"policy doc {d.get('metadata', {}).get('name')}: {[e.message for e in errors][:3]}",
        )
        for rule in d.get("spec", {}).get("rules", []):
            for rx in rule.get("match", {}).get("commands", []) + rule.get("match", {}).get(
                "sql", []
            ):
                try:
                    re.compile(rx)
                except re.error as exc:
                    failures.append(f"rule {rule['id']}: bad regex {rx!r}: {exc}")
                check(
                    not re.search(r"\(\?[=!<]|\\[1-9]", rx),
                    f"rule {rule['id']}: regex not RE2-compatible: {rx}",
                )

    tests = yaml.safe_load((ARCH / "policies" / "policy-tests.yaml").read_text(encoding="utf-8"))
    action_v = validator_for({"$ref": (SCHEMAS / "action.schema.json").as_uri()}, registry)
    for case in tests["cases"]:
        action = {"schema_version": "1.0", **case["action"]}
        check(
            action_v.is_valid(action), f"policy test '{case['name']}': action is not schema-valid"
        )
        ctx = {
            "roles": case.get("roles", tests["defaults"]["roles"]),
            "enforcement_mode": case.get("enforcement_mode", tests["defaults"]["enforcement_mode"]),
            **case.get("labels", {}),
        }
        got = evaluate(docs, action, ctx)
        check(
            got["result"] == case["expect"],
            f"policy test '{case['name']}': expected {case['expect']}, got {got}",
        )
        if "reason" in case:
            check(
                got.get("reason") == case["reason"],
                f"policy test '{case['name']}': reason {got.get('reason')}",
            )
        if "rule" in case:
            check(
                got.get("rule") == case["rule"],
                f"policy test '{case['name']}': rule {got.get('rule')}",
            )
        if "flagged" in case:
            check(
                got.get("flagged") == case["flagged"],
                f"policy test '{case['name']}': flagged {got.get('flagged')}",
            )


# ------------------------------------------------------------------ 5 risk


def risk_score(
    config: dict[str, Any], action_type: str, features: dict[str, Any]
) -> tuple[int, str]:
    spec = config["spec"]
    group_points: dict[str, int] = {}
    fired: set[str] = set()
    ops = {
        "equals": lambda a, b: a == b,
        "gte": lambda a, b: a >= b,
        "gt": lambda a, b: a > b,
        "lte": lambda a, b: a <= b,
        "lt": lambda a, b: a < b,
        "in": lambda a, b: a in b,
    }
    for rule in spec["rules"]:
        if rule["feature"] not in features:
            continue
        op = next(k for k in ops if k in rule)
        if ops[op](features[rule["feature"]], rule[op]):
            group_points[rule["group"]] = group_points.get(rule["group"], 0) + rule["points"]
            fired.add(rule["id"])
    raw = spec["base_by_type"][action_type] + sum(
        min(spec["group_caps"][g], pts) for g, pts in group_points.items()
    )
    score = max(0, min(100, raw))
    for floor in spec["floors"]:
        if floor["rule"] in fired:
            score = max(score, floor["min_score"])
    t = spec["thresholds"]
    category = "LOW" if score < t["medium"] else "MEDIUM" if score < t["high"] else "HIGH"
    return score, category


def check_risk() -> None:
    config = yaml.safe_load((ARCH / "risk" / "default-weights.yaml").read_text(encoding="utf-8"))
    rule_ids = [r["id"] for r in config["spec"]["rules"]]
    check(len(rule_ids) == len(set(rule_ids)), "risk: duplicate rule ids")
    for r in config["spec"]["rules"]:
        check(
            r["group"] in config["spec"]["group_caps"],
            f"risk rule {r['id']}: unknown group {r['group']}",
        )
    for f in config["spec"]["floors"]:
        check(f["rule"] in rule_ids, f"risk floor refers to unknown rule {f['rule']}")
    examples = yaml.safe_load((ARCH / "risk" / "worked-examples.yaml").read_text(encoding="utf-8"))
    action_names = {e["name"] for e in load_json(EXAMPLES / "actions.valid.json")["examples"]}
    for ex in examples["examples"]:
        if "action_example" in ex:
            check(
                ex["action_example"] in action_names,
                f"risk example {ex['name']}: unknown action example",
            )
        score, category = risk_score(config, ex["type"], ex["features"])
        exp = ex["expected"]
        check(
            (score, category) == (exp["score"], exp["category"]),
            f"risk example '{ex['name']}': expected {exp}, computed {score}/{category}",
        )


# ------------------------------------------------------------------ 6 events


def check_events(registry: Registry) -> None:
    event_v = validator_for({"$ref": (SCHEMAS / "events.schema.json").as_uri()}, registry)
    for ev in load_json(EXAMPLES / "events.json")["events"]:
        errors = list(event_v.iter_errors(ev))
        check(not errors, f"event {ev['type']}: {[e.message for e in errors][:3]}")


# ------------------------------------------------------------------ 7 openapi


def walk_refs(node: Any, found: list[str]) -> None:
    if isinstance(node, dict):
        if "$ref" in node and isinstance(node["$ref"], str):
            found.append(node["$ref"])
        for v in node.values():
            walk_refs(v, found)
    elif isinstance(node, list):
        for v in node:
            walk_refs(v, found)


def resolve_pointer(doc: Any, pointer: str) -> Any:
    for part in pointer.lstrip("/").split("/"):
        doc = doc[part.replace("~1", "/").replace("~0", "~")]
    return doc


def check_openapi(registry: Registry) -> dict[str, Any]:
    path = ARCH / "api" / "openapi.yaml"
    api = yaml.safe_load(path.read_text(encoding="utf-8"))
    check(api.get("openapi", "").startswith("3.1"), "openapi: must be 3.1.x")

    refs: list[str] = []
    walk_refs(api, refs)
    for ref in refs:
        file_part, _, pointer = ref.partition("#")
        target = api if not file_part else load_json((path.parent / file_part).resolve())
        try:
            if pointer:
                resolve_pointer(target, pointer)
        except (KeyError, TypeError):
            failures.append(f"openapi: unresolved $ref {ref}")

    op_ids: list[str] = []
    methods = {"get", "post", "put", "patch", "delete"}
    base = path.as_uri()
    for route, item in api["paths"].items():
        for method, op in item.items():
            if method not in methods:
                continue
            where = f"{method.upper()} {route}"
            op_ids.append(op.get("operationId", ""))
            check("operationId" in op, f"openapi {where}: missing operationId")
            check("security" in op, f"openapi {where}: missing explicit security")
            check(bool(op.get("responses")), f"openapi {where}: no responses")
            body = op.get("requestBody", {}).get("content", {}).get("application/json", {})
            if "example" in body:
                v = (
                    validator_for(body["schema"] | {"$id": base}, registry)
                    if "$ref" not in body["schema"]
                    else None
                )
                schema_ref = body["schema"].get("$ref")
                validator = (
                    validator_for({"$ref": f"{base}{schema_ref}"}, registry) if schema_ref else v
                )
                if validator:
                    errors = list(validator.iter_errors(body["example"]))
                    check(
                        not errors,
                        f"openapi {where} request example: {[e.message for e in errors][:3]}",
                    )
            for status, resp in op.get("responses", {}).items():
                if "$ref" in resp:
                    resp = resolve_pointer(api, resp["$ref"].lstrip("#"))
                for media in resp.get("content", {}).values():
                    schema = media.get("schema", {})
                    examples = []
                    if "example" in media:
                        examples.append(media["example"])
                    examples += [e["value"] for e in media.get("examples", {}).values()]
                    for example in examples:
                        ref = schema.get("$ref")
                        if not ref:
                            continue
                        validator = validator_for({"$ref": f"{base}{ref}"}, registry)
                        errors = list(validator.iter_errors(example))
                        check(
                            not errors,
                            f"openapi {where} {status} example: {[e.message for e in errors][:3]}",
                        )
    dupes = {o for o in op_ids if op_ids.count(o) > 1}
    check(not dupes, f"openapi: duplicate operationIds {dupes}")
    return api


# ------------------------------------------------------------------ 8 consistency


def check_consistency(api: dict[str, Any]) -> None:
    action_schema = load_json(SCHEMAS / "action.schema.json")
    events = load_json(SCHEMAS / "events.schema.json")
    sql = (ARCH / "database" / "schema.sql").read_text(encoding="utf-8")
    errors_doc = (ARCH / "11-errors-and-exceptions.md").read_text(encoding="utf-8")

    def sql_enum(name: str) -> list[str]:
        m = re.search(rf"CREATE TYPE reinly\.{name}\s+AS ENUM \((.*?)\);", sql, re.S)
        return re.findall(r"'([^']+)'", m.group(1)) if m else []

    types = action_schema["$defs"]["ActionType"]["enum"]
    sch = api["components"]["schemas"]
    check(types == sch["ActionTypeValue"]["enum"], "action types: action.schema vs openapi differ")
    check(types == sql_enum("action_type"), "action types: action.schema vs schema.sql differ")
    check(
        types == events["$defs"]["ActionType"]["enum"],
        "action types: action.schema vs events differ",
    )

    statuses = sch["ActionStatusValue"]["enum"]
    check(statuses == sql_enum("action_status"), "action statuses: openapi vs schema.sql differ")
    check(
        statuses == events["$defs"]["ActionStatus"]["enum"],
        "action statuses: openapi vs events differ",
    )
    transitions = set(
        re.findall(
            r"\('(\w+)', '(\w+)'\)",
            sql.split("action_status_transitions (from_status, to_status) VALUES")[1].split(";")[0],
        )
    )
    lifecycle = (ARCH / "02-request-lifecycle.md").read_text(encoding="utf-8")
    diagram = set(re.findall(r"^\s+(\w+) --> (\w+)", lifecycle, re.M))
    check(
        transitions == diagram,
        f"status transitions differ: sql-only {transitions - diagram}, "
        f"doc-only {diagram - transitions}",
    )

    problem_codes = set(sch["Problem"]["properties"]["code"]["enum"])
    reason_codes = {c for c in sch["ReasonCode"]["enum"] if c}
    doc_request = set(re.findall(r"^\| `([A-Z_]+)` \| \d{3} \|", errors_doc, re.M))
    doc_reasons = set(
        re.findall(
            r"^\| `([A-Z_]+)`(?: / `([A-Z_]+)`)? \| (?:blocked|rejected|cancelled|failed) \|",
            errors_doc,
            re.M,
        )
    )
    doc_reason_set = {c for pair in doc_reasons for c in pair if c}
    check(
        problem_codes == doc_request,
        f"problem codes differ: api-only {problem_codes - doc_request}, "
        f"doc-only {doc_request - problem_codes}",
    )
    check(
        reason_codes == doc_reason_set,
        f"reason codes differ: api-only {reason_codes - doc_reason_set}, "
        f"doc-only {doc_reason_set - reason_codes}",
    )


# ------------------------------------------------------------------ 10 design tokens

CONTRAST_PAIRS = [
    ("color-text", "color-surface"),
    ("color-text", "color-canvas"),
    ("color-text-muted", "color-surface"),
    ("color-text-muted", "color-canvas"),
    ("color-primary", "color-surface"),
    ("color-text-inverse", "color-primary"),
    ("risk-low-fg", "risk-low-bg"),
    ("risk-medium-fg", "risk-medium-bg"),
    ("risk-high-fg", "risk-high-bg"),
    ("risk-prohibited-fg", "risk-prohibited-bg"),
    ("status-success-fg", "color-surface"),
    ("status-failed-fg", "color-surface"),
    ("status-pending-fg", "color-surface"),
    ("status-neutral-fg", "color-surface"),
    ("color-text-inverse", "color-danger"),
    ("color-danger", "color-surface"),
]


def _hex_tokens(block: str) -> dict[str, str]:
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})", block))


def _luminance(hex_color: str) -> float:
    channels = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def check_design_tokens() -> None:
    design = ROOT / "docs" / "design"
    css = (design / "tokens.css").read_text(encoding="utf-8")
    light_block, dark_block = css.split('[data-theme="dark"]', 1)
    light = _hex_tokens(light_block)
    themes = {"light": light, "dark": {**light, **_hex_tokens(dark_block)}}
    for theme, tokens in themes.items():
        for fg, bg in CONTRAST_PAIRS:
            ratio = contrast(tokens[fg], tokens[bg])
            check(ratio >= 4.5, f"design tokens ({theme}): {fg} on {bg} contrast {ratio:.2f} < 4.5")
    prototype = (design / "prototype" / "index.html").read_text(encoding="utf-8")
    proto_light, _, proto_dark = prototype.partition('[data-theme="dark"]')
    proto_tokens = dict(re.findall(r"--([\w-]+):\s*([^;]+);", proto_light))
    proto_dark_tokens = dict(re.findall(r"--([\w-]+):\s*([^;]+);", proto_dark.split("}", 1)[0]))
    for name, value in re.findall(r"--([\w-]+):\s*([^;]+);", dark_block):
        check(
            proto_dark_tokens.get(name, "").strip() == value.strip(),
            f"prototype dark token --{name} differs from tokens.css",
        )
    for name, value in re.findall(r"--([\w-]+):\s*([^;]+);", light_block):
        check(
            proto_tokens.get(name, "").strip() == value.strip(),
            f"prototype token --{name} differs from tokens.css",
        )


# ------------------------------------------------------------------ 9 database


def check_database(dsn: str) -> None:
    db = f"reinly_design_check_{uuid.uuid4().hex[:8]}"
    psql = ["psql", "-v", "ON_ERROR_STOP=1", "-q", "-X"]
    subprocess.run([*psql, dsn, "-c", f"CREATE DATABASE {db}"], check=True)  # noqa: S603
    try:
        target = (
            re.sub(r"/[^/?]*(\?|$)", f"/{db}\\1", dsn, count=1)
            if "://" in dsn
            else f"{dsn} dbname={db}"
        )
        result = subprocess.run(  # noqa: S603
            [
                *psql,
                target,
                "-f",
                str(ARCH / "database" / "schema.sql"),
                "-f",
                str(ARCH / "database" / "schema_checks.sql"),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        check(
            result.returncode == 0 and "schema checks passed" in result.stdout,
            f"database checks failed: {result.stderr.strip()[-500:]}",
        )
    finally:
        subprocess.run([*psql, dsn, "-c", f"DROP DATABASE IF EXISTS {db}"], check=False)  # noqa: S603


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", metavar="DSN", help="also apply schema.sql to a scratch database")
    args = parser.parse_args()

    registry = build_registry()
    check_schemas_and_actions(registry)
    check_policies(registry)
    check_risk()
    check_events(registry)
    api = check_openapi(registry)
    check_consistency(api)
    check_design_tokens()
    if args.db:
        check_database(args.db)

    if failures:
        print(f"Design validation FAILED ({len(failures)} problems):")
        for f in failures:
            print("  -", f)
        return 1
    print("Design validation passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
