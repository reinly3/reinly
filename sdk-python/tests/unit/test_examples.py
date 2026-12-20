"""The plain-Python example runs end to end against the mock server (12.2.5)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def test_plain_agent_example(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("REINLY_BASE_URL", raising=False)
    monkeypatch.setenv("AGENT_WORKSPACE", str(tmp_path))
    spec = importlib.util.spec_from_file_location("plain_agent", EXAMPLES / "plain_agent.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.main()
    out = capsys.readouterr().out
    assert "remember to ship" in out
    assert "deleted build" in out
    assert not (tmp_path / "build").exists()
