"""Reference implementation of action normalisation and hashing (ADR-0006, task 2.2.2).

This is the *specification by example* that the server (reinly_server.intake.canonical)
and every SDK must match. It is deliberately small and dependency-free.

    hashed_payload = {schema_version, tenant_id, agent_id, type, target, parameters}
    action_hash    = "sha256:" + hex(sha256(JCS(hashed_payload)))

JCS is RFC 8785 (JSON Canonicalization Scheme). This implementation covers the JSON
values Reinly actions use: objects, arrays, strings, booleans, null, integers, and finite
floats (formatted like ECMAScript's Number.prototype.toString for the usual range).

Usage:
    python scripts/canonical_hash.py docs/architecture/schemas/examples/actions.valid.json
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import posixpath
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

SCHEMA_FILE = (
    Path(__file__).resolve().parent.parent
    / "docs"
    / "architecture"
    / "schemas"
    / "action.schema.json"
)

PARAM_DEFS = {
    "file_read": "FileReadParams",
    "file_write": "FileWriteParams",
    "file_modify": "FileModifyParams",
    "file_delete": "FileDeleteParams",
    "terminal_exec": "TerminalExecParams",
    "db_query": "DbParams",
    "db_write": "DbParams",
    "api_call": "ApiCallParams",
    "git_commit": "GitCommitParams",
    "git_push": "GitPushParams",
    "other": "OtherParams",
}
DEFAULT_PORTS = {"http": 80, "https": 443}


class NormalisationError(ValueError):
    """The action cannot be normalised (e.g. a path escapes its root)."""


# --------------------------------------------------------------------------- JCS


def _jcs_number(value: int | float) -> str:
    if isinstance(value, bool):  # bool is a subclass of int
        raise TypeError("bool is not a number")
    if isinstance(value, int):
        return str(value)
    if not math.isfinite(value):
        raise ValueError("NaN and Infinity are not allowed in JSON")
    if value == 0:
        return "0"
    if value.is_integer() and abs(value) < 1e21:
        return str(int(value))
    text = repr(value)  # shortest round-trip repr, same digits as ECMAScript
    if "e" in text:
        mantissa, exp = text.split("e")
        sign = "-" if exp.startswith("-") else "+"
        text = f"{mantissa}e{sign}{int(exp.lstrip('+-'))}"
    return text


def jcs(value: Any) -> str:
    """Serialise a JSON value canonically (RFC 8785)."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int | float):
        return _jcs_number(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ",".join(jcs(v) for v in value) + "]"
    if isinstance(value, dict):
        # RFC 8785 sorts keys by their UTF-16 code units.
        items = sorted(value.items(), key=lambda kv: kv[0].encode("utf-16-be"))
        return (
            "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + jcs(v) for k, v in items) + "}"
        )
    raise TypeError(f"not a JSON value: {type(value).__name__}")


# ------------------------------------------------------------------ normalisation


def _apply_defaults(params: dict[str, Any], param_schema: dict[str, Any]) -> dict[str, Any]:
    out = dict(params)
    for name, prop in param_schema.get("properties", {}).items():
        if name not in out and "default" in prop:
            out[name] = copy.deepcopy(prop["default"])
    return out


def _normalise_relative_path(path: str) -> str:
    if "\x00" in path:
        raise NormalisationError("NUL byte in path")
    candidate = path.replace("\\", "/")
    if candidate.startswith("/"):
        raise NormalisationError("path must be relative to its root")
    norm = posixpath.normpath(candidate)
    if norm == ".." or norm.startswith("../"):
        raise NormalisationError("path escapes its root")
    return "" if norm == "." else norm


def _normalise_url(url: str) -> str:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise NormalisationError("URL has no host")
    if parts.username or parts.password:
        raise NormalisationError("credentials in URL are not allowed")
    port = parts.port
    netloc = host if port in (None, DEFAULT_PORTS.get(scheme)) else f"{host}:{port}"
    path = parts.path or "/"
    return urlunsplit((scheme, netloc, path, parts.query, ""))  # fragment dropped


def normalise(action: dict[str, Any], tenant_id: str, agent_id: str) -> dict[str, Any]:
    """Return the hashed payload for an already schema-validated action."""
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    target = dict(action["target"])
    if target["kind"] == "file":
        target["path"] = _normalise_relative_path(target["path"])
    elif target["kind"] == "http":
        target["url"] = _normalise_url(target["url"])

    params = _apply_defaults(action["parameters"], schema["$defs"][PARAM_DEFS[action["type"]]])
    if action["type"] == "api_call" and "headers" in params:
        params["headers"] = {k.lower(): v for k, v in params["headers"].items()}

    return {
        "schema_version": action["schema_version"],
        "tenant_id": tenant_id,
        "agent_id": agent_id,
        "type": action["type"],
        "target": target,
        "parameters": params,
    }


def action_hash(hashed_payload: dict[str, Any]) -> str:
    digest = hashlib.sha256(jcs(hashed_payload).encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    examples = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    for ex in examples["examples"]:
        payload = normalise(ex["action"], examples["tenant_id"], examples["agent_id"])
        print(f"{ex['name']}: {action_hash(payload)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
