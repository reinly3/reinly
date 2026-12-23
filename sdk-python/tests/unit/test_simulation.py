"""The virtual company's agents only act when Reinly, or a person, said yes (14.17)."""

from __future__ import annotations

import importlib.util
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from reinly import Reinly
from reinly.testing import MockReinlyServer

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "simulate_company.py"


@pytest.fixture(scope="module")
def sim() -> ModuleType:
    spec = importlib.util.spec_from_file_location("simulate_company", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def pick(sim: ModuleType, name: str, index: int) -> tuple[Any, Any]:
    worker = next(w for w in sim.company("t") if w.name == name)
    return worker, worker.steps[index]


def when_asked(server: MockReinlyServer, decide: Callable[[str], None]) -> threading.Thread:
    """Play the person at the dashboard: act on the first request that appears."""

    def person() -> None:
        for _ in range(200):
            for action_id, action in list(server.actions.items()):
                if action["status"] == "pending_approval":
                    decide(action_id)
                    return
            time.sleep(0.02)

    thread = threading.Thread(target=person, daemon=True)
    thread.start()
    return thread


def run(
    sim: ModuleType,
    server: MockReinlyServer,
    who: tuple[str, int],
    patience_s: float = 10,
) -> tuple[str, Any]:
    worker, step = pick(sim, *who)
    board = sim.Board()
    with Reinly(server.url, server.api_key, environment="test") as client:
        return sim.do_step(client, worker, step, board, patience_s), board


def test_low_risk_runs_without_asking(sim: ModuleType) -> None:
    with MockReinlyServer() as server:
        outcome, _ = run(sim, server, ("support-agent", 0))
        assert outcome == "automatic"
        assert server.reports[0]["summary"].startswith("Simulated: ")


def test_runs_only_after_a_person_approves(sim: ModuleType) -> None:
    with MockReinlyServer(decide=lambda _a: "approval") as server:
        when_asked(server, server.approve)
        outcome, _ = run(sim, server, ("finance-agent", 1))
        assert outcome == "approved"
        assert len(server.reports) == 1


def test_gateway_agent_lets_reinly_run_it(sim: ModuleType) -> None:
    with MockReinlyServer(decide=lambda _a: "approval") as server:
        when_asked(server, server.approve)
        outcome, _ = run(sim, server, ("coding-agent", 2))
        assert outcome == "approved"
        assert server.reports == []  # the gateway reports, not the agent
        assert server.last_action()["result"]["source"] == "gateway"


def test_rejected_and_blocked_actions_never_run(
    sim: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    with MockReinlyServer(decide=lambda _a: "flagged") as server:
        when_asked(server, lambda i: server.reject(i, "the order was 49 USD"))
        assert run(sim, server, ("finance-agent", 2))[0] == "rejected"
        assert server.reports == []
    assert "the order was 49 USD" in capsys.readouterr().out
    with MockReinlyServer(decide=lambda _a: "deny") as server:
        assert run(sim, server, ("data-agent", 2))[0] == "blocked"
        assert server.reports == []


def test_no_answer_withdraws_the_request(sim: ModuleType) -> None:
    with MockReinlyServer(decide=lambda _a: "approval") as server:
        assert run(sim, server, ("finance-agent", 1), patience_s=0)[0] == "unanswered"
        assert server.last_action()["status"] == "cancelled"
        assert server.reports == []


def test_emergency_stop_ends_the_work(sim: ModuleType) -> None:
    with MockReinlyServer() as server:
        server.engage_global()
        worker, _ = pick(sim, "support-agent", 0)
        board = sim.Board()
        with Reinly(server.url, server.api_key, environment="test") as client:
            sim.work(client, worker, board, 0, 1)
        assert dict(board.results) == {"stopped": 1}
        assert server.reports == []


def test_an_outage_stops_the_work(sim: ModuleType) -> None:
    with MockReinlyServer() as server:
        server.fail_next(50)
        worker, _ = pick(sim, "support-agent", 0)
        board = sim.Board()
        with Reinly(server.url, server.api_key, environment="test", backoff_base=0.001) as client:
            sim.work(client, worker, board, 0, 1)
        assert dict(board.results) == {"failed": 1}
        assert server.reports == []


def test_cost_uses_the_made_up_prices(sim: ModuleType) -> None:
    with MockReinlyServer() as server:
        worker, step = pick(sim, "support-agent", 0)
        board = sim.Board()
        with Reinly(server.url, server.api_key, environment="test") as client:
            sim.do_step(client, worker, step, board, 1)
            client.usage.flush()
        assert server.usage[0]["provider"] == "simulated"
        assert board.cost == pytest.approx((12_000 * 0.5 + 700 * 1.5) / 1_000_000)


def test_refuses_a_remote_server(sim: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["simulate_company.py", "--api", "https://reinly.example.com"])
    with pytest.raises(SystemExit):
        sim.main()
