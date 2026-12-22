"""Alert rules, dashboard and Helm chart stay consistent with the code (tasks 18.17, 18.18)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from reinly_server.core.metrics import Metrics

ROOT = Path(__file__).resolve().parents[3]
OBSERVABILITY = ROOT / "infra" / "observability"
CHART = ROOT / "infra" / "helm" / "reinly"
SUFFIXES = ("_total", "_bucket", "_count", "_sum", "_created", "_info")


def exported_metrics() -> set[str]:
    registry = Metrics(service="test", env="test").registry
    return {metric.name for metric in registry.collect()}


def referenced(text: str) -> set[str]:
    names = set()
    for name in re.findall(r"\breinly_[a-z_]+", text):
        for suffix in SUFFIXES:
            if name.endswith(suffix):
                name = name[: -len(suffix)]
                break
        names.add(name)
    return names


def test_alerts_and_dashboard_use_only_metrics_the_api_exports() -> None:
    exported = exported_metrics()
    alerts = (OBSERVABILITY / "alerts.yml").read_text()
    dashboard = (OBSERVABILITY / "grafana" / "reinly-platform.json").read_text()
    assert referenced(alerts) - exported == set()
    assert referenced(dashboard) - exported == set()
    assert {"reinly_decisions", "reinly_global_stops_engaged"} <= referenced(alerts)


def test_every_alert_has_a_severity_and_a_summary() -> None:
    rules = [
        rule
        for group in yaml.safe_load((OBSERVABILITY / "alerts.yml").read_text())["groups"]
        for rule in group["rules"]
    ]
    assert len(rules) >= 10
    names = [rule["alert"] for rule in rules]
    assert len(names) == len(set(names))
    for rule in rules:
        assert rule["labels"]["severity"] in ("critical", "warning", "info"), rule["alert"]
        assert rule["annotations"]["summary"], rule["alert"]
        assert rule["expr"].strip(), rule["alert"]


def test_the_chart_ships_the_same_alerts() -> None:
    assert (CHART / "files" / "alerts.yml").read_text() == (
        OBSERVABILITY / "alerts.yml"
    ).read_text()


def test_dashboard_is_valid_grafana_json() -> None:
    dashboard = json.loads((OBSERVABILITY / "grafana" / "reinly-platform.json").read_text())
    ids = [panel["id"] for panel in dashboard["panels"]]
    assert len(ids) == len(set(ids))
    assert all(panel["targets"] for panel in dashboard["panels"])


def _paths(values: dict[str, Any], prefix: str = "") -> set[str]:
    found = set()
    for key, value in values.items():
        path = f"{prefix}.{key}" if prefix else key
        found.add(path)
        if isinstance(value, dict):
            found |= _paths(value, path)
    return found


def test_chart_templates_only_use_values_that_exist() -> None:
    values = _paths(yaml.safe_load((CHART / "values.yaml").read_text()))
    used = set()
    for template in (CHART / "templates").glob("*"):
        used |= set(re.findall(r"\.Values\.([A-Za-z0-9_.]+)", template.read_text()))
    assert {u.rstrip(".") for u in used} - values == set()


def test_chart_metadata() -> None:
    chart = yaml.safe_load((CHART / "Chart.yaml").read_text())
    assert chart["apiVersion"] == "v2"
    assert chart["name"] == "reinly"
