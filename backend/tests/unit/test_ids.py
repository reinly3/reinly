from __future__ import annotations

import re

import pytest

from reinly_server.core.ids import PREFIXES, is_valid_id, new_id, new_ulid

ULID_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")


def test_ulid_format() -> None:
    assert ULID_RE.match(new_ulid())


@pytest.mark.parametrize("prefix", sorted(PREFIXES))
def test_new_id_has_prefix_and_is_valid(prefix: str) -> None:
    value = new_id(prefix)
    assert value.startswith(prefix + "_")
    assert is_valid_id(value, prefix)


def test_ids_sort_by_creation_time() -> None:
    assert new_ulid(1_700_000_000_000) < new_ulid(1_700_000_000_001) < new_ulid(1_800_000_000_000)


def test_ids_are_unique() -> None:
    assert len({new_id("act") for _ in range(5000)}) == 5000


def test_unknown_prefix_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown ID prefix"):
        new_id("xyz")


@pytest.mark.parametrize(
    "value",
    [
        "agt_01JFAKEAGENT0000000000000",  # 25 chars
        "agt_01JFAKEAGENT00000000000000L",
        "agt_01jfakeagent00000000000000",  # lower case
        "agt_01JFAKEIGENT00000000000000",  # 'I' is not Crockford
        "xyz_01JFAKEAGENT00000000000000",  # unknown prefix
        "",
    ],
)
def test_invalid_ids(value: str) -> None:
    assert not is_valid_id(value)


def test_prefix_mismatch() -> None:
    assert not is_valid_id(new_id("agt"), "act")


def test_timestamp_out_of_range() -> None:
    with pytest.raises(ValueError, match="out of ULID range"):
        new_ulid(2**48)
