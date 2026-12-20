from __future__ import annotations

from collections.abc import Iterator

import pytest

from reinly import Reinly
from reinly.testing import MockReinlyServer


@pytest.fixture
def server() -> Iterator[MockReinlyServer]:
    with MockReinlyServer() as mock:
        yield mock


def make_client(server: MockReinlyServer, **options: object) -> Reinly:
    values: dict[str, object] = {
        "environment": "test",
        "backoff_base": 0.001,
        "backoff_max": 0.01,
        "approval_timeout_s": 5,
    }
    values.update(options)
    return Reinly(server.url, server.api_key, **values)  # type: ignore[arg-type]


@pytest.fixture
def client(server: MockReinlyServer) -> Reinly:
    return make_client(server)
