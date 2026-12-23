"""The virtual company demo gets the decisions its script promises (14.17, no database)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from reinly_server.actions.canonical import normalise, resource_string, validate_action
from reinly_server.policies.documents import default_pack
from reinly_server.policies.engine import ActionInput, AgentContext, CompiledPolicySet
from reinly_server.risk.config import default_config
from reinly_server.risk.engine import assess, combine
from reinly_server.risk.features import AgentStats, RiskContext

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "simulate_company.py"
TENANT = "ten_01JF0000000000000000000000"
AGENT = "agt_01JF0000000000000000000000"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("simulate_company", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


SIM = load()
STEPS = [(w, s) for w in SIM.company("0101-000000") for s in w.steps]


@pytest.mark.parametrize(("worker", "step"), STEPS, ids=lambda x: getattr(x, "says", None))
def test_each_step_gets_the_promised_decision(worker, step) -> None:  # type: ignore[no-untyped-def]
    action = step.action.to_dict()
    validate_action(action)
    payload = normalise(action, TENANT, AGENT)
    resource = resource_string(payload["type"], payload["target"], payload["parameters"])
    policies = CompiledPolicySet([(d, 1) for d in default_pack()], version=1)
    policy = policies.evaluate(
        AgentContext(AGENT, worker.roles, AGENT, worker.mode, ()),
        ActionInput(payload["type"], resource, payload["parameters"]),
    )
    # A new agent, as in the demo; unregistered resources count as internal.
    context = RiskContext(
        type=payload["type"], target=payload["target"], parameters=payload["parameters"],
        resource=resource, sensitivity="internal", enforcement_mode=worker.mode,
        agent=AgentStats(age_hours=0.1),
    )  # fmt: skip
    risk = assess(context, default_config())
    assert combine(policy.effect, policy.category_floor, risk.category) == step.expect


def test_agents_stay_below_the_behaviour_rules() -> None:
    """From five actions an hour, refusals raise an agent's score and the script would drift."""
    assert all(len(worker.steps) < 5 for worker in SIM.company("x"))


def test_nothing_real_can_be_reached() -> None:
    """Outside addresses are reserved example hosts; only the coding agent uses the gateway."""
    for worker, step in STEPS:
        target = step.action.to_dict()["target"]
        if target["kind"] == "http":
            assert target["url"].split("/")[2].endswith(".example.com")
        if worker.mode == "gateway":
            assert target["kind"] in ("file", "terminal")
            assert step.action.to_dict()["parameters"].get("argv", ["echo"])[0] == "echo"
            assert target.get("path", "simulation/").startswith("simulation/")


def test_every_kind_of_outcome_is_shown() -> None:
    assert {s.expect for _, s in STEPS} == {"LOW", "MEDIUM", "HIGH", "PROHIBITED"}
