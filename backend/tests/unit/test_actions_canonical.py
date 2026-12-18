"""Canonical actions, lifecycle and audit chain primitives (Phase 5), no database needed."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from reinly_server.actions.canonical import (
    MAX_ACTION_BYTES,
    SCHEMA_PATH,
    ActionInvalidError,
    action_hash,
    canonicalise,
    jcs,
    normalise_relative_path,
    normalise_url,
)
from reinly_server.actions.evaluation import (
    Decision,
    EvaluationRequest,
    EvaluationUnavailableError,
    UnavailableEvaluator,
)
from reinly_server.actions.lifecycle import (
    FINAL,
    STATUSES,
    TRANSITIONS,
    IllegalTransitionError,
    check_transition,
)
from reinly_server.actions.service import summarise
from reinly_server.audit.chain import CheckpointSigner, chain_entry, entry_hash, format_occurred_at
from reinly_server.audit.models import ZERO_HASH
from reinly_server.core.redaction import REDACTED

ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = ROOT / "docs" / "architecture" / "schemas" / "examples"
MIGRATION = ROOT / "backend" / "migrations" / "versions" / "0004_actions_executions_chain_outbox.py"
TENANT = "ten_01JF0000000000000000000000"
AGENT = "agt_01JF0000000000000000000000"


def _load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((EXAMPLES / name).read_text(encoding="utf-8"))
    return data


def _action(**overrides: Any) -> dict[str, Any]:
    action: dict[str, Any] = {
        "schema_version": "1.0",
        "type": "file_read",
        "target": {"kind": "file", "root": "workspace", "path": "src/app.py"},
        "parameters": {},
    }
    action.update(overrides)
    return action


# ------------------------------------------------------------------ design conformance


def test_packaged_schema_is_the_design_schema() -> None:
    design = ROOT / "docs" / "architecture" / "schemas" / "action.schema.json"
    assert json.loads(SCHEMA_PATH.read_text()) == json.loads(design.read_text())


def test_golden_hash_vectors_reproduce() -> None:
    examples = _load("actions.valid.json")
    by_name = {e["name"]: e for e in examples["examples"]}
    vectors = _load("hash-vectors.json")["vectors"]
    assert vectors
    for vector in vectors:
        example = by_name[vector["name"]]
        result = canonicalise(example["action"], examples["tenant_id"], examples["agent_id"])
        assert result.hashed_payload == vector["hashed_payload"], vector["name"]
        assert jcs(result.hashed_payload) == vector["jcs"], vector["name"]
        assert result.action_hash == vector["action_hash"], vector["name"]


def test_documented_invalid_actions_are_rejected() -> None:
    examples = _load("actions.invalid.json")
    for example in examples["examples"]:
        with pytest.raises(ActionInvalidError):
            canonicalise(example["action"], TENANT, AGENT)


def test_equivalent_spellings_hash_the_same() -> None:
    a = canonicalise(_action(), TENANT, AGENT)
    b = canonicalise(
        _action(
            target={"kind": "file", "root": "workspace", "path": "./src/../src//app.py"},
            context={"session_id": "different"},
        ),
        TENANT,
        AGENT,
    )
    assert a.action_hash == b.action_hash
    assert a.resource == "file:workspace:src/app.py"
    other_agent = canonicalise(_action(), TENANT, "agt_01JF0000000000000000000001")
    assert other_agent.action_hash != a.action_hash


# ------------------------------------------------------------------ normalisation and sanitising


@pytest.mark.parametrize("path", ["/etc/passwd", "../x", "a/../../x", "a\x00b", "\\\\server\\x"])
def test_paths_outside_the_root_are_rejected(path: str) -> None:
    with pytest.raises(ActionInvalidError):
        normalise_relative_path(path)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("HTTPS://API.Example.COM:443/v1?q=1#frag", "https://api.example.com/v1?q=1"),
        ("http://example.com", "http://example.com/"),
        ("http://example.com:8080/a", "http://example.com:8080/a"),
        ("https://example.com./x", "https://example.com/x"),
    ],
)
def test_url_normalisation(url: str, expected: str) -> None:
    assert normalise_url(url) == expected


@pytest.mark.parametrize(
    "url", ["https://user:pw@example.com/", "https:///nohost", "http://x:99999/"]
)
def test_bad_urls_are_rejected(url: str) -> None:
    with pytest.raises(ActionInvalidError):
        normalise_url(url)


def test_auth_headers_are_refused_in_any_case() -> None:
    for name in ("Authorization", "COOKIE", "x-api-key", "Proxy-Authorization"):
        action = _action(
            type="api_call",
            target={"kind": "http", "url": "https://api.example.com/x"},
            parameters={"method": "GET", "headers": {name: "value"}},
        )
        with pytest.raises(ActionInvalidError):
            canonicalise(action, TENANT, AGENT)


def test_schema_errors_carry_json_pointers() -> None:
    with pytest.raises(ActionInvalidError) as caught:
        canonicalise(_action(type="file_delete", parameters={"recursive": "yes"}), TENANT, AGENT)
    pointers = [e["pointer"] for e in caught.value.errors]
    assert any(p.startswith("/action/parameters") for p in pointers)
    with pytest.raises(ActionInvalidError):
        canonicalise("not an object", TENANT, AGENT)


def test_oversized_actions_are_refused() -> None:
    content = "x" * (MAX_ACTION_BYTES + 10)
    action = _action(
        type="file_write",
        target={"kind": "file", "root": "workspace", "path": "big.txt"},
        parameters={"content": content},
    )
    with pytest.raises(ActionInvalidError):
        canonicalise(action, TENANT, AGENT)


def test_resource_strings() -> None:
    def resource(action: dict[str, Any]) -> str:
        return canonicalise(action, TENANT, AGENT).resource

    assert resource(
        _action(type="terminal_exec", target={"kind": "terminal", "sandbox": "default"},
                parameters={"argv": ["ls"]})
    ) == "terminal:default"  # fmt: skip
    assert resource(
        _action(type="db_query", target={"kind": "database", "connection": "app_db"},
                parameters={"sql": "select 1"})
    ) == "database:app_db"  # fmt: skip
    assert resource(
        _action(type="api_call", target={"kind": "http", "url": "https://API.example.com/a?b=1"},
                parameters={"method": "GET"})
    ) == "http:https://api.example.com/a"  # fmt: skip
    assert resource(
        _action(type="git_push", target={"kind": "git", "repo": "reinly"},
                parameters={"branch": "main"})
    ) == "git:reinly:main"  # fmt: skip


def test_audit_summaries_are_redacted_and_short() -> None:
    secret = "AKIA" + "ABCDEFGHIJKLMNOP"
    summary = summarise(
        {"sql": "x" * 5000, "env": {"password": "not-a-real-value"}, "note": secret}
    )
    assert len(summary["sql"]) <= 513
    assert summary["env"]["password"] == REDACTED
    assert secret not in json.dumps(summary)


def test_jcs_rules() -> None:
    assert jcs({"b": 1, "a": [True, None, 1.5, "é"]}) == '{"a":[true,null,1.5,"é"],"b":1}'
    assert jcs(1e21) == "1e+21"
    assert jcs(2.0) == "2"
    with pytest.raises(ValueError, match="NaN"):
        jcs(float("nan"))
    assert action_hash({"a": 1}).startswith("sha256:")


# ------------------------------------------------------------------ lifecycle


def test_transition_table_matches_the_database() -> None:
    sql = MIGRATION.read_text(encoding="utf-8")
    block = sql[sql.index("INSERT INTO reinly.action_status_transitions") :]
    block = block[: block.index(";")]
    pairs = set(re.findall(r"\('([a-z_]+)', '([a-z_]+)'\)", block))
    assert pairs == set(TRANSITIONS)


def test_final_states_have_no_way_out() -> None:
    for status in FINAL:
        assert not [t for f, t in TRANSITIONS if f == status]
    assert set(STATUSES) >= {s for pair in TRANSITIONS for s in pair}


@pytest.mark.parametrize(
    ("current", "target"),
    [("blocked", "approved"), ("proposed", "approved"), ("succeeded", "failed"),
     ("pending_approval", "executing"), ("rejected", "approved")],
)  # fmt: skip
def test_illegal_transitions_are_refused(current: str, target: str) -> None:
    with pytest.raises(IllegalTransitionError):
        check_transition(current, target)


# ------------------------------------------------------------------ evaluation


async def test_without_a_decision_engine_nothing_is_allowed() -> None:
    request = EvaluationRequest(TENANT, AGENT, "act_x", {}, "file:w:x", "gateway", ())
    with pytest.raises(EvaluationUnavailableError):
        await UnavailableEvaluator().evaluate(request)


def test_decision_scores_are_bounded() -> None:
    with pytest.raises(ValueError, match="risk_score"):
        Decision(outcome="allow", category="LOW", risk_score=101)


# ------------------------------------------------------------------ audit chain


def _row(**overrides: Any) -> Any:
    values: dict[str, Any] = {
        "tenant_id": TENANT,
        "id": 7,
        "occurred_at": datetime(2027, 1, 15, 10, 0, 0, 120, tzinfo=UTC),
        "event_type": "action.proposed",
        "actor_type": "agent",
        "actor_id": AGENT,
        "subject_type": "action",
        "subject_id": "act_x",
        "request_id": "req_1",
        "data": {"b": 2, "a": 1},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_chain_entry_format() -> None:
    entry = chain_entry(_row(), 3)
    assert entry["occurred_at"] == "2027-01-15T10:00:00.000120Z"
    assert entry["chain_index"] == 3
    assert format_occurred_at(datetime(2027, 1, 1, tzinfo=UTC)) == "2027-01-01T00:00:00.000000Z"


def test_chain_hash_depends_on_content_and_previous_hash() -> None:
    first = entry_hash(ZERO_HASH, chain_entry(_row(), 1))
    assert len(first) == 32
    assert first == entry_hash(ZERO_HASH, chain_entry(_row(data={"a": 1, "b": 2}), 1))
    assert first != entry_hash(ZERO_HASH, chain_entry(_row(data={"a": 1, "b": 3}), 1))
    assert first != entry_hash(b"\x01" * 32, chain_entry(_row(), 1))
    assert first != entry_hash(ZERO_HASH, chain_entry(_row(), 2))


def test_checkpoint_signatures() -> None:
    signer = CheckpointSigner("unit-test-master-secret-" + "y" * 16)
    digest = b"\x02" * 32
    signature = signer.sign(TENANT, 10, digest)
    assert signer.verify(TENANT, 10, digest, signature)
    assert not signer.verify(TENANT, 11, digest, signature)
    assert not signer.verify(TENANT, 10, b"\x03" * 32, signature)
    other = CheckpointSigner("unit-test-master-secret-" + "z" * 16)
    assert not other.verify(TENANT, 10, digest, signature)
    assert signer.key_id.startswith("audit-")
