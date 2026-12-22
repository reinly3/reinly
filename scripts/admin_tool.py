#!/usr/bin/env python3
"""Admin actions that have no dashboard screen yet, for manual testing (task 18.19).

Signs in with an admin account and calls the API. Used by the team testing guide
(docs/testing/team-testing-guide.md):

    export REINLY_ADMIN_EMAIL=admin@test.local REINLY_ADMIN_PASSWORD='...'
    python scripts/admin_tool.py risk-base file_read 40     # reads become MEDIUM
    python scripts/admin_tool.py risk-base file_read 80     # reads become HIGH (flagged)
    python scripts/admin_tool.py risk-base file_read reset  # back to the default
    python scripts/admin_tool.py rotate-key agt_...         # new key; old one revoked in 60 s
    python scripts/admin_tool.py export-policies policies.yaml
    python scripts/admin_tool.py import-policies policies.yaml
    python scripts/admin_tool.py verify-audit

Windows PowerShell: ``$env:REINLY_ADMIN_EMAIL="admin@test.local"`` and so on. Needs ``httpx``.
Never use it against production.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time
from pathlib import Path

import httpx

DEFAULT_WEIGHTS = (
    Path(__file__).resolve().parents[1]
    / "backend" / "src" / "reinly_server" / "risk" / "default-weights.yaml"
)  # fmt: skip


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=["risk-base", "rotate-key", "export-policies",
                                            "import-policies", "verify-audit"])  # fmt: skip
    parser.add_argument("args", nargs="*")
    default_api = os.environ.get("REINLY_BASE_URL", "http://127.0.0.1:8000")
    parser.add_argument("--api", default=default_api)
    a = parser.parse_args()
    email, password = os.environ.get("REINLY_ADMIN_EMAIL"), os.environ.get("REINLY_ADMIN_PASSWORD")
    if not (email and password):
        parser.error("set REINLY_ADMIN_EMAIL and REINLY_ADMIN_PASSWORD")

    with httpx.Client(base_url=a.api, timeout=30) as c:
        login = c.post("/v1/admin/auth/login", json={"email": email, "password": password})
        if login.status_code != 200:
            print(f"sign-in refused: {login.status_code}")
            return 1
        h = {"Authorization": f"Bearer {login.json()['access_token']}"}

        if a.command == "risk-base":
            if len(a.args) != 2:
                parser.error("risk-base <action_type> <points|reset>")
            action_type, value = a.args
            current = c.get("/v1/risk/config", headers=h)
            content = copy.deepcopy(current.json()["content"])
            bases = content["spec"]["base_by_type"]
            if value == "reset":  # the packaged default (backend/.../risk/default-weights.yaml)
                import yaml

                defaults = yaml.safe_load(DEFAULT_WEIGHTS.read_text())["spec"]["base_by_type"]
                bases[action_type] = defaults[action_type]
            else:
                bases[action_type] = int(value)
            etag = current.headers.get("ETag", '"1"')
            note = f"manual test: {action_type} base"
            reply = c.put("/v1/risk/config", headers={**h, "If-Match": etag},
                          json={"content": content, "change_note": note})  # fmt: skip
            print(f"{reply.status_code}: {action_type} base = {bases[action_type]}")
            return 0 if reply.is_success else 1

        if a.command == "rotate-key":
            if len(a.args) != 1:
                parser.error("rotate-key <agent_id>")
            reply = c.post(f"/v1/agents/{a.args[0]}/keys", headers=h,
                           json={"revoke_existing_after_seconds": 60})  # fmt: skip
            if not reply.is_success:
                print(f"{reply.status_code}: {reply.text[:300]}")
                return 1
            print("new API key (shown once; copy it now):", reply.json()["api_key"])
            print("the old key stops working in 60 seconds")
            return 0

        if a.command == "export-policies":
            reply = c.get("/v1/policies/export", headers=h)
            Path(a.args[0] if a.args else "policies.yaml").write_text(reply.text)
            print(f"{reply.status_code}: written to {a.args[0] if a.args else 'policies.yaml'}")
            return 0 if reply.is_success else 1

        if a.command == "import-policies":
            if len(a.args) != 1:
                parser.error("import-policies <file.yaml>")
            body = {"source_yaml": Path(a.args[0]).read_text(), "mode": "merge",
                    "change_note": "manual test import"}  # fmt: skip
            reply = c.post("/v1/policies/import", headers=h, json=body)
            print(f"{reply.status_code}: {reply.text[:400]}")
            return 0 if reply.is_success else 1

        job = c.post("/v1/audit/verify", headers=h).json()
        for _ in range(300):
            state = c.get(f"/v1/audit/verify/{job['job_id']}", headers=h).json()
            if state["status"] in ("passed", "failed"):
                print(json.dumps(state, indent=2))
                return 0 if state["status"] == "passed" else 1
            time.sleep(0.2)
        print("verification still running; try again")
        return 1


if __name__ == "__main__":
    sys.exit(main())
