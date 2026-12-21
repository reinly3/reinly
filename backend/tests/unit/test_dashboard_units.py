"""Unit tests for the dashboard read helpers (13.1.6 feed filters, 13.2.2 'today')."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from reinly_server.core.errors import ValidationFailedError
from reinly_server.dashboard.router import start_of_today
from reinly_server.events.router import parse_type_filter, stream_id, wanted

AGENT = "agt_01MABJB96K1N6J7AYWTDWQARTN"


def event(event_type: str, agent_id: str | None = AGENT) -> dict[str, object]:
    return {"type": event_type, "data": {} if agent_id is None else {"agent_id": agent_id}}


def test_no_filter_means_every_type() -> None:
    assert parse_type_filter(None) is None
    assert parse_type_filter("  ") is None
    assert wanted(event("anything.at_all"), None, None)


def test_prefix_and_exact_type_filters() -> None:
    types = parse_type_filter("action.*, approval.requested, killswitch")
    assert wanted(event("action.decided"), types, None)
    assert wanted(event("approval.requested"), types, None)
    assert wanted(event("killswitch.changed"), types, None)
    assert not wanted(event("approval.decided"), types, None)
    assert not wanted(event("actions.decided"), types, None)  # "action." is not "actions."
    assert not wanted(event("agent.registered"), types, None)


@pytest.mark.parametrize("raw", ["action.*;x", "Action.decided", "a.b.c", "*", "action.**"])
def test_bad_type_filters_are_rejected(raw: str) -> None:
    with pytest.raises(ValidationFailedError):
        parse_type_filter(raw)


def test_too_many_type_filters_are_rejected() -> None:
    with pytest.raises(ValidationFailedError):
        parse_type_filter(",".join(["a.b"] * 21))


def test_agent_filter_drops_events_without_that_agent() -> None:
    assert wanted(event("action.decided"), None, AGENT)
    assert not wanted(event("action.decided", "agt_01MABJB96K1N6J7AYWTDWQARTP"), None, AGENT)
    assert not wanted(event("policy.changed", None), None, AGENT)
    assert not wanted({"type": "x.y", "data": "not a dict"}, None, AGENT)


def test_stream_ids_compare_numerically() -> None:
    assert stream_id("9-0") < stream_id("10-0")
    assert stream_id("10-2") < stream_id("10-10")


def test_today_starts_at_local_midnight() -> None:
    now = datetime(2026, 12, 21, 20, 0, tzinfo=UTC)  # 01:30 on the 22nd in Kolkata
    assert start_of_today("Asia/Kolkata", now) == datetime(2026, 12, 21, 18, 30, tzinfo=UTC)
    assert start_of_today(None, now) == datetime(2026, 12, 21, tzinfo=UTC)


@pytest.mark.parametrize("tz", ["Mars/Olympus", "../../etc/passwd", ""])
def test_unknown_time_zones_are_rejected(tz: str) -> None:
    if tz == "":
        assert start_of_today(tz, datetime.now(UTC)).tzinfo is not None  # empty = default
        return
    with pytest.raises(ValidationFailedError):
        start_of_today(tz, datetime.now(UTC))
