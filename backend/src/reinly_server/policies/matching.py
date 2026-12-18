"""Matchers used by roles and policies (6.2.4, 08-policy-language.md §2-4).

* **Resource globs:** ``*`` matches within one segment (never across ``/`` or ``:``),
  ``**`` across segments, ``**/`` also matches nothing. A bare ``**`` matches everything.
* **Regexes** (commands, SQL) use RE2 when the ``google-re2`` package is installed: linear
  time, so an admin's regex can't hang evaluation. Without it, Python ``re`` is used, but
  only for patterns inside the RE2 subset (no lookaround, backreferences or possessive
  quantifiers), and inputs are capped by the action schema.
* **Verbs** per action type, command text and SQL statement kinds follow the reference
  evaluator in scripts/validate_design.py, so the design's policy tests apply unchanged.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable
from functools import lru_cache
from typing import Any, Protocol

try:  # pragma: no cover - depends on the platform's wheels
    import re2 as _re2

    RE2_AVAILABLE = True
except ImportError:  # pragma: no cover
    _re2 = None
    RE2_AVAILABLE = False

VERB_BY_TYPE = {
    "file_read": "read",
    "db_query": "read",
    "file_write": "write",
    "db_write": "write",
    "git_commit": "write",
    "file_modify": "modify",
    "file_delete": "delete",
    "terminal_exec": "execute",
    "git_push": "execute",
    "other": "execute",
}
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
SQL_KINDS = frozenset(
    {"SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "CREATE", "ALTER", "DROP", "TRUNCATE",
     "GRANT", "REVOKE", "COPY", "CALL"}
)  # fmt: skip
# Constructs outside the RE2 subset: lookahead/lookbehind, backreferences, possessive or
# atomic groups, conditionals.
_NOT_RE2 = re.compile(r"\(\?[=!<>]|\(\?P=|\(\?\(|\\[1-9]|[*+?}]\+")
MAX_PATTERN_LENGTH = 1024


class InvalidPatternError(ValueError):
    pass


class Searcher(Protocol):
    def search(self, text: str) -> Any: ...


def verb_of(action_type: str, parameters: dict[str, Any]) -> str:
    if action_type == "api_call":
        return "read" if parameters.get("method") in READ_METHODS else "write"
    return VERB_BY_TYPE[action_type]


def type_matches(patterns: list[str], action_type: str) -> bool:
    return any(
        p == "*" or p == action_type or (p.endswith("_*") and action_type.startswith(p[:-1]))
        for p in patterns
    )


@lru_cache(maxsize=4096)
def glob(pattern: str) -> re.Pattern[str]:
    """Compile a resource glob to an anchored regex (linear: no nested quantifiers)."""
    out = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/:]*"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(f"^{out}$", re.S)


def glob_matches(patterns: list[str], resource: str) -> bool:
    return any(glob(p).match(resource) for p in patterns)


@lru_cache(maxsize=4096)
def compile_regex(pattern: str) -> Searcher:
    if len(pattern) > MAX_PATTERN_LENGTH:
        raise InvalidPatternError("pattern too long")
    if _NOT_RE2.search(pattern):
        raise InvalidPatternError("not RE2 syntax (no lookaround, backreferences or possessive)")
    try:
        if _re2 is not None:
            compiled: Searcher = _re2.compile(pattern)
        else:
            compiled = re.compile(pattern)
    except Exception as exc:
        raise InvalidPatternError(str(exc)) from exc
    return compiled


def regex_matches(patterns: list[str], text: str) -> bool:
    return any(compile_regex(p).search(text) for p in patterns)


def command_text(parameters: dict[str, Any]) -> str:
    """The shell string, or argv joined with spaces (each argument shell-quoted)."""
    if "shell" in parameters:
        return str(parameters["shell"])
    return " ".join(shlex.quote(str(a)) for a in parameters.get("argv", []))


_SQL_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)


def sql_statement_kinds(sql: str) -> set[str]:
    """First keyword of each statement; anything unrecognised is ``OTHER``."""
    kinds: set[str] = set()
    for statement in _SQL_COMMENT.sub(" ", sql).split(";"):
        words = statement.strip().lstrip("(").split()
        if words:
            word = words[0].upper()
            kinds.add(word if word in SQL_KINDS else "OTHER")
    return kinds


LabelLookup = Callable[[str], tuple[str | None, str]]  # resource -> (environment, sensitivity)


def no_labels(resource: str) -> tuple[str | None, str]:
    """Unregistered resources: environment unknown (matches nothing), sensitivity internal."""
    return None, "internal"
