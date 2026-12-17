"""Redaction of secrets in logs and stored payloads (tasks 3.1.9, later reused by 5.2.6).

Two layers:

* **Key-based:** any mapping key that looks like a secret (password, token, api_key,
  authorization, …) has its whole value replaced.
* **Pattern-based:** secret-looking substrings inside any string are replaced, e.g.
  bearer tokens, Reinly API keys, AWS access keys, GitHub tokens, JWTs, PEM private keys,
  and passwords inside connection URLs.

Redaction never raises: if something can't be processed it is replaced, not passed through.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from itertools import pairwise
from typing import Any

REDACTED = "[REDACTED]"
MAX_DEPTH = 20

# A mapping key is secret if one of its words (split on _, -, . and camelCase) is in
# SECRET_WORDS, or two adjacent words form a pair in SECRET_PAIRS. Whole-word matching
# avoids false hits such as "input_tokens" or "key_prefix".
SECRET_WORDS = frozenset(
    {
        "password", "passwd", "passphrase", "pwd", "secret", "secrets", "token", "apikey",
        "authorization", "cookie", "cookies", "credential", "credentials", "signature", "dsn",
    }
)  # fmt: skip
SECRET_PAIRS = frozenset(
    {("api", "key"), ("private", "key"), ("access", "key"), ("secret", "key"), ("session", "key")}
)
_WORD_SPLIT_RE = re.compile(r"[_\-.\s]+|(?<=[a-z0-9])(?=[A-Z])")

# (pattern, replacement). Order matters: specific patterns before generic ones.
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
        REDACTED,
    ),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 " + REDACTED),
    (re.compile(r"\brk_(live|test)_[A-Za-z0-9_-]{8,}"), REDACTED),
    (re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), REDACTED),
    (re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), REDACTED),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), REDACTED),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), REDACTED),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), REDACTED),
    # scheme://user:password@host -> scheme://user:[REDACTED]@host
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s:/@]+):[^\s@/]+@"), r"\1:" + REDACTED + "@"),
    # key=value / key: value pairs inside free text
    (
        re.compile(
            r"(?i)\b(password|passwd|secret|token|api[_-]?key|client[_-]?secret)(\s*[=:]\s*)"
            r"(\"[^\"]*\"|'[^']*'|[^\s,;&]+)"
        ),
        r"\1\2" + REDACTED,
    ),
]


def redact_text(text: str) -> str:
    """Replace secret-looking substrings in ``text``."""
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def is_secret_key(key: str) -> bool:
    """True if a mapping key names a secret (see SECRET_WORDS / SECRET_PAIRS)."""
    words = [w.lower() for w in _WORD_SPLIT_RE.split(key) if w]
    if any(w in SECRET_WORDS for w in words):
        return True
    return any(pair in SECRET_PAIRS for pair in pairwise(words))


def redact(value: Any, *, _depth: int = 0) -> Any:
    """Return a redacted copy of a JSON-like value (dicts, lists, strings, scalars)."""
    if _depth > MAX_DEPTH:
        return REDACTED
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if is_secret_key(key) and v not in (None, ""):
                out[key] = REDACTED
            else:
                out[key] = redact(v, _depth=_depth + 1)
        return out
    if isinstance(value, list | tuple | set | frozenset):
        return [redact(v, _depth=_depth + 1) for v in value]
    if value is None or isinstance(value, bool | int | float):
        return value
    return redact_text(str(value))
