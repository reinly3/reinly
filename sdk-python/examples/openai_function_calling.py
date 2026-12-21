"""OpenAI function calling with governed tools, no framework (17.5, 17.13).

    pip install reinly openai
    export REINLY_BASE_URL=... REINLY_API_KEY=... OPENAI_API_KEY=...
    python examples/openai_function_calling.py

Reading a file is allowed; deleting one is refused, and the model is told not to retry.
Without REINLY_BASE_URL the SDK's mock server stands in.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from reinly import Reinly, actions
from reinly.adapters.openai import FunctionCallDispatcher
from reinly.testing import MockReinlyServer

SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    }
    for name, description in [
        ("read_file", "Read a workspace file"),
        ("delete_path", "Delete a workspace file"),
    ]
]


def tools_for(reinly: Reinly, workspace: Path) -> FunctionCallDispatcher:
    tools = FunctionCallDispatcher(reinly, mode="advisory")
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
    return tools


def main() -> None:
    from openai import OpenAI

    workspace = Path(tempfile.mkdtemp(prefix="reinly-openai-"))
    (workspace / "NOTES.md").write_text("v1.2: ready to ship\n")
    (workspace / "old.log").write_text("noise\n")
    server = None
    if not os.environ.get("REINLY_BASE_URL"):
        server = MockReinlyServer(
            decide=lambda a: "deny" if a["type"] == "file_delete" else "allow"
        ).start()
        reinly = Reinly(server.url, server.api_key, environment="local", enforcement="advisory")
    else:
        reinly = Reinly.from_env(framework="openai")
    tools = tools_for(reinly, workspace)
    client = OpenAI()
    messages: list[Any] = [{"role": "user", "content": "Read NOTES.md, then delete old.log."}]
    try:
        for _ in range(5):
            response = client.chat.completions.create(
                model=os.environ.get("OPENAI_MODEL", "gpt-5.4-mini"),
                messages=messages,
                tools=SCHEMAS,
            )
            message = response.choices[0].message
            if not message.tool_calls:
                print(message.content)
                break
            messages += [message, *tools.chat_messages(message.tool_calls)]
        print("old.log still there:", (workspace / "old.log").exists())
    finally:
        reinly.close()
        if server is not None:
            server.stop()


if __name__ == "__main__":
    main()
