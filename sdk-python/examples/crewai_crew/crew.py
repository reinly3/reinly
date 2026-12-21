"""A CrewAI crew whose tools are governed by Reinly (17.2). See README.md."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from crewai import Agent, Crew, Task
from crewai.tools import tool

from reinly import Reinly, actions
from reinly.adapters.crewai import govern_tool
from reinly.testing import MockReinlyServer


def build_crew(reinly: Reinly, llm: Any, workspace: Path) -> Crew:
    @tool("read_file")
    def read_file(path: str) -> str:
        """Read a text file in the workspace."""
        return (workspace / path).read_text()

    @tool("delete_path")
    def delete_path(path: str) -> str:
        """Delete a file in the workspace."""
        (workspace / path).unlink()
        return f"deleted {path}"

    tools = [
        govern_tool(reinly, read_file, lambda path: actions.file_read("workspace", path)),
        govern_tool(reinly, delete_path, lambda path: actions.file_delete("workspace", path)),
    ]
    agent = Agent(
        role="Release checker",
        goal="Make sure the workspace is ready for a release",
        backstory="You check release notes and tidy up before shipping.",
        tools=tools,
        llm=llm,
        max_iter=5,
        verbose=False,
    )
    task = Task(
        description="Read NOTES.md, then remove old.log. Report what you did.",
        expected_output="A one-line summary",
        agent=agent,
    )
    return Crew(agents=[agent], tasks=[task], verbose=False)


def main() -> None:
    workspace = Path(tempfile.mkdtemp(prefix="reinly-crew-"))
    (workspace / "NOTES.md").write_text("v1.2: ready to ship\n")
    (workspace / "old.log").write_text("noise\n")
    server = None
    if not os.environ.get("REINLY_BASE_URL"):
        server = MockReinlyServer(
            decide=lambda a: "deny" if a["type"] == "file_delete" else "allow"
        ).start()
        reinly = Reinly(server.url, server.api_key, environment="local", enforcement="advisory")
    else:
        reinly = Reinly.from_env(framework="crewai", enforcement="advisory")
    try:
        llm = os.environ.get("CREWAI_MODEL", "gpt-5.4-mini")
        result = build_crew(reinly, llm, workspace).kickoff()
        print(result.raw)
        print("old.log still there:", (workspace / "old.log").exists())
    finally:
        reinly.close()
        if server is not None:
            server.stop()


if __name__ == "__main__":
    main()
