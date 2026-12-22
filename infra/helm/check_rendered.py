#!/usr/bin/env python3
"""Checks on the rendered Helm chart (task 18.17). Run after ``helm template``:

    helm template t infra/helm/reinly > /tmp/out.yaml
    python3 infra/helm/check_rendered.py /tmp/out.yaml

Fails if a rendered manifest breaks one of the deployment rules:

* every container runs as non-root, with a read-only root filesystem, no privilege
  escalation, all capabilities dropped, and resource limits;
* no Secret is rendered (secrets come from existing Secrets, never from values);
* secrets reach containers only through ``envFrom`` secret references, never as literal
  environment values that look like credentials;
* the gateway Service is cluster-internal, and a NetworkPolicy lets only the API pods in;
* the API and gateway have readiness and liveness probes;
* the API and gateway each have a PodDisruptionBudget.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import yaml

SECRET_NAME = re.compile(r"(SECRET|PASSWORD|TOKEN|KEK|_KEY$|DATABASE_URL|REDIS_URL)")


def containers(doc: dict[str, Any]) -> list[dict[str, Any]]:
    spec = doc["spec"]["template"]["spec"]
    return list(spec.get("containers", [])) + list(spec.get("initContainers", []))


def _component(policy: dict[str, Any]) -> str | None:
    labels = policy["spec"]["podSelector"].get("matchLabels", {})
    return labels.get("app.kubernetes.io/component")


def check(docs: list[dict[str, Any]]) -> list[str]:
    problems: list[str] = []
    kinds = {(d["kind"], d["metadata"]["name"]) for d in docs}
    for doc in docs:
        kind, name = doc["kind"], doc["metadata"]["name"]
        if kind == "Secret":
            problems.append(f"Secret {name} is rendered; use an existing Secret")
        if kind not in ("Deployment", "Job"):
            continue
        for c in containers(doc):
            where = f"{kind}/{name}/{c['name']}"
            sc = c.get("securityContext", {})
            expected = {"runAsNonRoot": True, "readOnlyRootFilesystem": True,
                        "allowPrivilegeEscalation": False}  # fmt: skip
            for field, value in expected.items():
                if sc.get(field) is not value:
                    problems.append(f"{where}: securityContext.{field} must be {value}")
            if "ALL" not in sc.get("capabilities", {}).get("drop", []):
                problems.append(f"{where}: must drop ALL capabilities")
            if not c.get("resources", {}).get("limits"):
                problems.append(f"{where}: needs resource limits")
            for env in c.get("env", []):
                if "value" in env and SECRET_NAME.search(env["name"]):
                    problems.append(f"{where}: {env['name']} is a literal value; use a Secret")
            if kind == "Deployment":
                for probe in ("readinessProbe", "livenessProbe"):
                    if probe not in c:
                        problems.append(f"{where}: missing {probe}")
    for component in ("api", "gateway"):
        deployments = [d for d in docs if d["kind"] == "Deployment"
                       and d["metadata"]["name"].endswith(f"-{component}")]  # fmt: skip
        if deployments and ("PodDisruptionBudget", deployments[0]["metadata"]["name"]) not in kinds:
            problems.append(f"{component}: no PodDisruptionBudget")
    for doc in docs:
        if doc["kind"] == "Service" and doc["metadata"]["name"].endswith("-gateway"):
            if doc["spec"].get("type", "ClusterIP") != "ClusterIP":
                problems.append("the gateway Service must be ClusterIP")
            policies = [
                p for p in docs if p["kind"] == "NetworkPolicy" and _component(p) == "gateway"
            ]
            if not policies:
                problems.append("no NetworkPolicy protects the gateway")
            for policy in policies:
                for rule in policy["spec"].get("ingress", []):
                    sources = rule.get("from", [])
                    if not sources or any(
                        s.get("podSelector", {}).get("matchLabels", {})
                        .get("app.kubernetes.io/component") != "api" for s in sources
                    ):  # fmt: skip
                        problems.append("gateway ingress must come from API pods only")
    return problems


def main() -> int:
    problems = []
    for path in sys.argv[1:]:
        docs = [d for d in yaml.safe_load_all(Path(path).read_text()) if d]
        if not docs:
            problems.append(f"{path}: nothing rendered")
        problems += [f"{path}: {p}" for p in check(docs)]
    for problem in problems:
        print(problem, file=sys.stderr)
    print("chart checks passed" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
