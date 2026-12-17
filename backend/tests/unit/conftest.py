from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from reinly_server.core.config import Settings
from reinly_server.core.container import Container, ReadinessCheck
from reinly_server.main import create_app

from .fakes import ok_check


def build_app(settings: Settings, checks: dict[str, ReadinessCheck] | None = None) -> FastAPI:
    """An app with a fake container: no database or Redis needed."""
    container = Container(
        settings=settings,
        readiness_checks=checks
        if checks is not None
        else {"database": ok_check, "redis": ok_check},
    )
    return create_app(container=container, configure_logs=False)


@pytest.fixture
def app_factory(settings: Settings) -> Callable[..., FastAPI]:
    def factory(checks: dict[str, ReadinessCheck] | None = None) -> FastAPI:
        return build_app(settings, checks)

    return factory


@pytest.fixture
def client(app_factory: Callable[..., FastAPI]) -> TestClient:
    return TestClient(app_factory())
