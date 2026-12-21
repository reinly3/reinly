"""Claude tool use with governed tools, no framework (17.6, 17.13).

    pip install reinly anthropic
    export REINLY_BASE_URL=... REINLY_API_KEY=... ANTHROPIC_API_KEY=...
    python examples/anthropic_tool_use.py

Reading a file is allowed; deleting one comes back as a tool_result with is_error and a
"do not retry" message. Without REINLY_BASE_URL the SDK's mock server stands in.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from reinly import Reinly, actions
from reinly.adapters.anthropic import ToolUseDispatcher
from reinly.testing import MockReinlyServer

SCHEMAS: list[dict[str, Any]] = [
    {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    }
    for name, description in [
        ("read_file", "Read a workspace file"),
        ("delete_path", "Delete a workspace file"),
    ]
]


def main() -> None:
    import anthropic

    workspace = Path(tempfile.mkdtemp(prefix="reinly-claude-"))
    (workspace / "NOTES.md").write_text("v1.2: ready to ship\n")
    (workspace / "old.log").write_text("noise\n")
    server = None
    if not os.environ.get("REINLY_BASE_URL"):
        server = MockReinlyServer(
            decide=lambda a: "deny" if a["type"] == "file_delete" else "allow"
        ).start()
        reinly = Reinly(server.url, server.api_key, environment="local", enforcement="advisory")
    else:
        reinly = Reinly.from_env(framework="anthropic")
    tools = ToolUseDispatcher(reinly, mode="advisory")
    tools.register(
        "read_file",
        lambda path: (workspace / path).read_text(),
        lambda path: actions.file_read("workspace", path),
    )
    tools.register(
        "delete_path",
        lambda path: (workspace / path).unlink(),
        lambda path: actions.file_delete("workspace", path),
    )
    client = anthropic.Anthropic()
    messages: list[Any] = [{"role": "user", "content": "Read NOTES.md, then delete old.log."}]
    try:
        for _ in range(5):
            response = client.messages.create(
                model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5"),
                max_tokens=1024,
                tools=SCHEMAS,
                messages=messages,
            )
            if response.stop_reason != "tool_use":
                print("".join(b.text for b in response.content if b.type == "text"))
                break
            messages += [
                {"role": "assistant", "content": response.content},
                {"role": "user", "content": tools.tool_results(response.content)},
            ]
        print("old.log still there:", (workspace / "old.log").exists())
    finally:
        reinly.close()
        if server is not None:
            server.stop()


if __name__ == "__main__":
    main()
