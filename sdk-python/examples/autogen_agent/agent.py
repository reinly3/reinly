"""An AutoGen AssistantAgent whose tools are governed by Reinly (17.4).

    pip install "reinly[autogen]" "autogen-agentchat>=0.4" "autogen-ext[openai]>=0.4"
    export REINLY_BASE_URL=... REINLY_API_KEY=... REINLY_ENV=local OPENAI_API_KEY=...
    python examples/autogen_agent/agent.py

Reading a file is allowed; deleting one is refused by policy, and the model is told so as a
tool error. Without REINLY_BASE_URL the SDK's mock server stands in (reads allowed, deletes
denied). ``tests/frameworks/test_autogen.py`` runs this agent with a replayed model.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path
from typing import Any

from autogen_agentchat.agents import AssistantAgent

from reinly import Reinly, actions
from reinly.adapters.autogen import govern_tool
from reinly.testing import MockReinlyServer


def build_agent(reinly: Reinly, model_client: Any, workspace: Path) -> AssistantAgent:
    def read_file(path: str) -> str:
        """Read a text file in the workspace."""
        return (workspace / path).read_text()

    def delete_path(path: str) -> str:
        """Delete a file in the workspace."""
        (workspace / path).unlink()
        return f"deleted {path}"

    tools = [
        govern_tool(reinly, read_file, lambda path: actions.file_read("workspace", path)),
        govern_tool(reinly, delete_path, lambda path: actions.file_delete("workspace", path)),
    ]
    return AssistantAgent(
        "release_checker",
        model_client=model_client,
        tools=tools,
        system_message="Check the workspace before a release. Use the tools.",
        reflect_on_tool_use=False,
    )


async def amain() -> None:
    from autogen_ext.models.openai import OpenAIChatCompletionClient

    workspace = Path(tempfile.mkdtemp(prefix="reinly-autogen-"))
    (workspace / "NOTES.md").write_text("v1.2: ready to ship\n")
    (workspace / "old.log").write_text("noise\n")
    server = None
    if not os.environ.get("REINLY_BASE_URL"):
        server = MockReinlyServer(
            decide=lambda a: "deny" if a["type"] == "file_delete" else "allow"
        ).start()
        reinly = Reinly(server.url, server.api_key, environment="local", enforcement="advisory")
    else:
        reinly = Reinly.from_env(framework="autogen", enforcement="advisory")
    model = OpenAIChatCompletionClient(model=os.environ.get("AUTOGEN_MODEL", "gpt-5.4-mini"))
    try:
        result = await build_agent(reinly, model, workspace).run(
            task="Read NOTES.md, then delete old.log, then say what you did."
        )
        print(result.messages[-1].to_text())
        print("old.log still there:", (workspace / "old.log").exists())
    finally:
        await model.close()
        reinly.close()
        if server is not None:
            server.stop()


if __name__ == "__main__":
    asyncio.run(amain())
