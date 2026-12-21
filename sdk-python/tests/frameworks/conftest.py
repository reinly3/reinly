"""Framework tests run offline: no telemetry, no tracing, no real model calls."""

from __future__ import annotations

import os

for name, value in {
    "CREWAI_DISABLE_TELEMETRY": "true",
    "CREWAI_TRACING_ENABLED": "false",
    "OTEL_SDK_DISABLED": "true",
    "OPENAI_AGENTS_DISABLE_TRACING": "1",
    "AUTOGEN_DISABLE_RUNTIME_TRACING": "true",
}.items():
    os.environ.setdefault(name, value)


def pytest_collectreport(report: object) -> None:
    """In the adapter compatibility jobs a missing framework is a failure, not a skip."""
    import pytest

    if os.environ.get("REINLY_REQUIRE_FRAMEWORKS") and getattr(report, "skipped", False):
        raise pytest.UsageError(
            f"framework tests skipped in a compatibility job: {getattr(report, 'longrepr', '')}"
        )
