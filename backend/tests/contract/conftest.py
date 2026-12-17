from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

DESIGN_SPEC = Path(__file__).resolve().parents[3] / "docs" / "architecture" / "api" / "openapi.yaml"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    here = Path(__file__).resolve().parent
    for item in items:
        if here in item.path.resolve().parents:
            item.add_marker(pytest.mark.contract)


@pytest.fixture(scope="session")
def design_spec() -> dict[str, Any]:
    spec: dict[str, Any] = yaml.safe_load(DESIGN_SPEC.read_text(encoding="utf-8"))
    return spec
