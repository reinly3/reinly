"""Governance metrics on /metrics (task 18.18)."""

from __future__ import annotations

import re

from reinly_server.workers import snapshot_metrics

from .test_decisions import Setup, agent, propose, read, set_base
from .test_decisions import setup as setup  # pytest fixture

STOP = {"reason": "metrics test", "confirmation": "STOP ALL AGENTS"}


def value(text: str, name: str, labels: str = "") -> float:
    pattern = (
        rf"^{re.escape(name)}{re.escape(labels)}\s+([0-9.e+-]+)$"
        if labels
        else (rf"^{re.escape(name)}(?:\{{[^}}]*\}})?\s+([0-9.e+-]+)$")
    )
    found = [float(m) for m in re.findall(pattern, text, re.MULTILINE)]
    assert found, f"{name}{labels} not in /metrics"
    return sum(found)


def test_decisions_and_governance_gauges_are_exported(setup: Setup) -> None:
    developer = agent(setup, roles=["developer"])
    assert propose(setup, developer, read())["status"] == "approved"
    set_base(setup, 40)
    assert propose(setup, developer, read(), wait_seconds=0)["status"] == "pending_approval"
    engaged = setup.client.post("/v1/kill-switch/global/engage", json=STOP, headers=setup.admin)
    assert engaged.status_code == 200, engaged.text
    try:
        container = setup.client.app.state.container  # type: ignore[attr-defined]
        assert container.metrics is not None
        setup.client.portal.call(snapshot_metrics, container.session_factory, container.metrics)  # type: ignore[union-attr]
        text = setup.client.get("/metrics").text
    finally:
        setup.client.post(
            "/v1/kill-switch/global/release", json={"reason": "x"}, headers=setup.admin
        )

    approved = 'reinly_decisions_total{category="LOW",outcome="allow",status="approved"}'
    assert value(text, approved.split("{")[0], "{" + approved.split("{")[1]) >= 1
    assert value(text, "reinly_decisions_total") >= 2
    assert value(text, "reinly_pending_approvals") >= 1
    assert value(text, "reinly_oldest_pending_approval_seconds") >= 0
    assert value(text, "reinly_global_stops_engaged") >= 1
    assert value(text, "reinly_audit_unsealed_entries") >= 0
    assert value(text, "reinly_metrics_snapshot_timestamp_seconds") > 0
