"""The CrewAI example crew end to end with a scripted model (17.2)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("crewai")

from crewai.llms.base_llm import BaseLLM

from reinly import Reinly
from reinly.adapters.base import GovernanceHalt
from reinly.testing import MockReinlyServer

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "crewai_crew" / "crew.py"


class ScriptedLLM(BaseLLM):
    """Plays back ReAct-format replies, and remembers what it was shown."""

    replies: list[str]
    prompts: list[str]

    def call(self, messages: Any, *args: Any, **kwargs: Any) -> str:
        self.prompts.append(str(messages))
        return self.replies.pop(0)

    def supports_function_calling(self) -> bool:
        return False


def step(tool: str, path: str) -> str:
    return f'Thought: next step\nAction: {tool}\nAction Input: {{"path": "{path}"}}'


def load_example() -> Any:
    spec = importlib.util.spec_from_file_location("crewai_example", EXAMPLE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def workspace(tmp_path: Path) -> Path:
    (tmp_path / "NOTES.md").write_text("v1.2: ready to ship\n")
    (tmp_path / "old.log").write_text("noise\n")
    return tmp_path


def test_reads_are_allowed_and_the_delete_is_refused(tmp_path: Path) -> None:
    example = load_example()
    llm = ScriptedLLM(
        model="scripted",
        replies=[
            step("read_file", "NOTES.md"),
            step("delete_path", "old.log"),
            "Thought: the delete was blocked\nFinal Answer: notes read; delete blocked",
        ],
        prompts=[],
    )
    deny_deletes = lambda a: "deny" if a["type"] == "file_delete" else "allow"  # noqa: E731
    with MockReinlyServer(decide=deny_deletes) as server:
        reinly = Reinly(server.url, server.api_key, environment="test", enforcement="advisory")
        result = example.build_crew(reinly, llm, workspace(tmp_path)).kickoff()
        types = [a["payload"]["type"] for a in server.actions.values()]
    assert result.raw == "notes read; delete blocked"
    assert (tmp_path / "old.log").exists()
    assert types == ["file_read", "file_delete"]
    shown = "\n".join(llm.prompts)
    assert "v1.2: ready to ship" in shown  # the allowed read's output reached the model
    assert "Blocked by governance" in shown and "Do not retry" in shown


def test_an_outage_stops_the_crew(tmp_path: Path) -> None:
    example = load_example()
    llm = ScriptedLLM(model="scripted", replies=[step("delete_path", "old.log")] * 3, prompts=[])
    with MockReinlyServer() as server:
        reinly = Reinly(
            server.url, server.api_key, environment="test", enforcement="advisory", max_retries=0
        )
        server.fail_next(50, 503)
        with pytest.raises(GovernanceHalt):
            example.build_crew(reinly, llm, workspace(tmp_path)).kickoff()
    assert (tmp_path / "old.log").exists()
