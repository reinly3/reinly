from __future__ import annotations

import pytest

from reinly_server.core.config import Settings, load_settings


@pytest.fixture
def settings() -> Settings:
    return load_settings(env="test")
