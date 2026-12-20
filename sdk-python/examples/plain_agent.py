"""A plain Python agent governed by Reinly (task 12.2.5).

Run it against your Reinly server:

    export REINLY_BASE_URL=http://localhost:8000 REINLY_API_KEY=rk_live_... REINLY_ENV=local
    python examples/plain_agent.py

Without REINLY_BASE_URL it starts the SDK's mock server, so you can see the flow offline.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

from reinly import ActionRejected, GovernanceUnavailable, Reinly, actions
from reinly.testing import MockReinlyServer


def build_agent(reinly: Reinly, workspace: Path) -> dict[str, object]:
    """The agent's tools. Each one is governed: it runs only if Reinly allows it."""

    @reinly.governed(lambda name: actions.file_read("workspace", name), mode="advisory")
    def read_file(name: str) -> str:
        return (workspace / name).read_text()

    @reinly.governed(
        lambda name: actions.file_delete("workspace", name, recursive=True), mode="advisory"
    )
    def delete_dir(name: str) -> str:
        shutil.rmtree(workspace / name)
        return f"deleted {name}"

    return {"read_file": read_file, "delete_dir": delete_dir}


def main() -> None:
    workspace = Path(os.environ.get("AGENT_WORKSPACE") or tempfile.mkdtemp(prefix="reinly-demo-"))
    (workspace / "build").mkdir(parents=True, exist_ok=True)
    (workspace / "notes.txt").write_text("remember to ship\n")

    server = None
    if not os.environ.get("REINLY_BASE_URL"):
        # Offline demo: reads are allowed, deletes need a human, and "a human" approves
        # after one second.
        server = MockReinlyServer(
            decide=lambda a: "approval" if a["type"] == "file_delete" else "allow"
        ).start()

        def human() -> None:
            time.sleep(1)
            for action in list(server.actions.values()):
                if action["status"] == "pending_approval":
                    print("  (a human approves it in the dashboard)")
                    server.approve(action["action_id"])

        threading.Thread(target=human, daemon=True).start()
        reinly = Reinly(server.url, server.api_key, environment="local")
    else:
        reinly = Reinly.from_env(framework="plain-python")

    tools = build_agent(reinly, workspace)
    try:
        print("read notes.txt ->", tools["read_file"]("notes.txt"))  # type: ignore[operator]
        print("delete build/ (waits for approval) ...")
        print(" ->", tools["delete_dir"]("build"))  # type: ignore[operator]
    except ActionRejected as error:
        print("governance said no:", error)
    except GovernanceUnavailable as error:
        print("Reinly is unavailable, so nothing ran:", error)
    finally:
        reinly.close()
        if server is not None:
            server.stop()


if __name__ == "__main__":
    main()
