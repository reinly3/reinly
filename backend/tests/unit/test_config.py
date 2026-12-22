from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from reinly_server.core.config import DEFAULT_DATABASE_URL, DEFAULT_SECRET_KEY, load_settings

STRONG_KEY = "k" * 48
PROD_DB = "postgresql://reinly:a-real-generated-password@db.internal:5432/reinly"


def test_defaults_are_local_and_use_asyncpg(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("REINLY_ENV", "REINLY_DATABASE_URL", "REINLY_SECRETS_DIR"):
        monkeypatch.delenv(var, raising=False)
    s = load_settings()
    assert s.env == "local"
    assert s.is_local
    assert s.database_url.get_secret_value().startswith("postgresql+asyncpg://")


def test_plain_postgres_url_is_switched_to_asyncpg() -> None:
    s = load_settings(database_url="postgresql://u:p@h:5432/d")
    assert s.database_url.get_secret_value() == "postgresql+asyncpg://u:p@h:5432/d"


def test_environment_variables_use_reinly_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REINLY_LOG_LEVEL", "debug")
    monkeypatch.setenv("REINLY_DB_STATEMENT_TIMEOUT_MS", "1500")
    s = load_settings()
    assert s.log_level == "debug"
    assert s.db_statement_timeout_ms == 1500


def test_secrets_are_not_shown_in_repr() -> None:
    s = load_settings(secret_key=STRONG_KEY)
    assert STRONG_KEY not in repr(s)
    assert "reinly-local-only" not in repr(s)


@pytest.mark.parametrize("env", ["dev", "staging", "production"])
def test_placeholder_secret_is_refused_outside_local(env: str) -> None:
    with pytest.raises(ValidationError, match="REINLY_SECRET_KEY"):
        load_settings(env=env, database_url=PROD_DB, secret_key=DEFAULT_SECRET_KEY)


def test_short_secret_is_refused_outside_local() -> None:
    with pytest.raises(ValidationError, match="REINLY_SECRET_KEY"):
        load_settings(env="production", database_url=PROD_DB, secret_key="short-but-real")  # noqa: S106 - test value


def test_placeholder_database_credentials_are_refused_outside_local() -> None:
    with pytest.raises(ValidationError, match="REINLY_DATABASE_URL"):
        load_settings(env="staging", secret_key=STRONG_KEY, database_url=DEFAULT_DATABASE_URL)


def test_production_with_real_values_loads() -> None:
    s = load_settings(
        env="production", secret_key=STRONG_KEY, database_url=PROD_DB,
        tls_terminated_by_proxy=True, internal_tls="not_required",  # 18.6
    )  # fmt: skip
    assert not s.is_local


def test_secrets_can_be_loaded_from_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "secret_key").write_text(STRONG_KEY + "\n", encoding="utf-8")
    monkeypatch.setenv("REINLY_SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("REINLY_SECRET_KEY", raising=False)
    assert load_settings().secret_key.get_secret_value() == STRONG_KEY


def test_environment_variable_wins_over_secret_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "secret_key").write_text(STRONG_KEY, encoding="utf-8")
    monkeypatch.setenv("REINLY_SECRETS_DIR", str(tmp_path))
    monkeypatch.setenv("REINLY_SECRET_KEY", "x" * 40)
    assert load_settings().secret_key.get_secret_value() == "x" * 40
