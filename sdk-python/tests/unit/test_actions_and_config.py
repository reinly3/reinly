"""Typed actions (12.1.4) and configuration (12.1.2, 12.1.10)."""

from __future__ import annotations

import pytest

from reinly import ConfigurationError, ReinlyConfig, actions
from reinly.actions import Action

KEY = "rk_test_" + "k" * 43


def test_helpers_build_schema_shaped_actions() -> None:
    assert actions.file_write("workspace", "a.txt", "hi", overwrite=True).to_dict() == {
        "schema_version": "1.0",
        "type": "file_write",
        "target": {"kind": "file", "root": "workspace", "path": "a.txt"},
        "parameters": {"content": "hi", "overwrite": True},
    }
    assert actions.terminal(["pytest", "-q"]).parameters == {"argv": ["pytest", "-q"]}
    assert actions.db_query("app_db", "SELECT 1", params=[1]).target == {
        "kind": "database",
        "connection": "app_db",
    }
    assert actions.api_call("https://x.test/a", "post", credential_ref="crm").parameters == {
        "method": "POST",
        "credential_ref": "crm",
    }
    assert actions.git_push("reinly", "main", force=True).parameters == {
        "branch": "main",
        "force": True,
    }
    assert actions.other("mcp:calendar", "create_event", {"title": "x"}).type == "other"
    assert actions.file_read("workspace", "a").resource == "file:workspace:a"


def test_bad_actions_are_refused_locally() -> None:
    with pytest.raises(ValueError, match="exactly one"):
        actions.terminal(["ls"], shell="ls")
    with pytest.raises(ValueError, match="unknown action type"):
        Action("teleport", {"kind": "x"})
    with pytest.raises(ValueError, match="kind"):
        Action("file_read", {})


def test_context_is_added_without_changing_the_action() -> None:
    base = actions.file_read("workspace", "a")
    with_context = base.with_context(tool_name="read", session_id=None)
    assert with_context.context == {"tool_name": "read"}
    assert base.context == {}
    assert with_context.to_dict()["context"] == {"tool_name": "read"}


def test_config_requires_url_and_key_and_https() -> None:
    with pytest.raises(ConfigurationError):
        ReinlyConfig(base_url="", api_key=KEY)
    with pytest.raises(ConfigurationError):
        ReinlyConfig(base_url="https://reinly.example", api_key="")
    with pytest.raises(ConfigurationError, match="https"):
        ReinlyConfig(base_url="http://reinly.example", api_key=KEY)
    assert ReinlyConfig(base_url="http://localhost:8000", api_key=KEY)
    assert ReinlyConfig(base_url="http://api:8000", api_key=KEY, environment="local")


def test_there_is_no_fail_open_option() -> None:
    with pytest.raises(ConfigurationError, match="no fail-open"):
        ReinlyConfig(base_url="https://r.example", api_key=KEY, on_unavailable="allow")  # type: ignore[arg-type]
    with pytest.raises(ConfigurationError, match="REINLY_ENV=local"):
        ReinlyConfig(base_url="https://r.example", api_key=KEY, on_unavailable="raise_only_in_dev")
    dev = ReinlyConfig(
        base_url="http://localhost:1",
        api_key=KEY,
        environment="local",
        on_unavailable="raise_only_in_dev",
    )
    assert dev.dev_fast_fail


def test_api_key_is_not_in_repr() -> None:
    config = ReinlyConfig(base_url="https://r.example", api_key=KEY)
    assert KEY not in repr(config)


def test_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REINLY_BASE_URL", "https://r.example")
    monkeypatch.setenv("REINLY_API_KEY", KEY)
    monkeypatch.setenv("REINLY_ENFORCEMENT", "advisory")
    config = ReinlyConfig.from_env(read_timeout=3)
    assert (config.base_url, config.enforcement, config.read_timeout) == (
        "https://r.example",
        "advisory",
        3,
    )
