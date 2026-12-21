"""Prefixed ULID identifiers, e.g. ``agt_01JF8Z3K6Q9W2YB7T4N5R0XH1C`` (database design §1).

A ULID is 48 bits of millisecond timestamp followed by 80 random bits, encoded as 26
Crockford base32 characters. IDs therefore sort roughly by creation time, which keeps
B-tree indexes compact and makes logs easy to read.
"""

from __future__ import annotations

import re
import secrets
import time

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ULID_LENGTH = 26
PREFIXES = frozenset(
    {
        "ten", "usr", "ses", "agt", "key", "tgt", "rsl", "pol", "pdv", "psv", "rcv",
        "act", "dec", "apr", "apd", "exe", "whk", "prc", "crd", "req", "alr",
    }
)  # fmt: skip
_ID_RE = re.compile(r"^([a-z]{3})_([0-9A-HJKMNP-TV-Z]{26})$")


def new_ulid(timestamp_ms: int | None = None) -> str:
    """Return a new 26-character ULID string."""
    ms = int(time.time() * 1000) if timestamp_ms is None else timestamp_ms
    if not 0 <= ms < 2**48:
        raise ValueError("timestamp out of ULID range")
    value = (ms << 80) | secrets.randbits(80)
    chars = []
    for _ in range(ULID_LENGTH):
        chars.append(CROCKFORD[value & 0x1F])
        value >>= 5
    return "".join(reversed(chars))


def new_id(prefix: str) -> str:
    """Return a new prefixed ID such as ``agt_01JF…``."""
    if prefix not in PREFIXES:
        raise ValueError(f"unknown ID prefix {prefix!r}")
    return f"{prefix}_{new_ulid()}"


def is_valid_id(value: str, prefix: str | None = None) -> bool:
    """True if ``value`` is a well-formed prefixed ID (optionally with a given prefix)."""
    match = _ID_RE.match(value)
    if not match or match.group(1) not in PREFIXES:
        return False
    return prefix is None or match.group(1) == prefix
