"""Canonical actions: validation, normalisation, resource strings and hashing (5.1.1-5.1.5).

Server implementation of docs/architecture/06-canonical-action.md and ADR-0006. It must
produce exactly the hashes of the reference implementation (scripts/canonical_hash.py) and
the golden vectors in docs/architecture/schemas/examples/hash-vectors.json; a unit test
checks both. ``action.schema.json`` here is a copy of the design file, also checked by a test.

    hashed_payload = {schema_version, tenant_id, agent_id, type, target, parameters}
    action_hash    = "sha256:" + hex(sha256(JCS(hashed_payload)))      # RFC 8785
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import posixpath
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from jsonschema import Draft202012Validator

SCHEMA_PATH = Path(__file__).with_name("action.schema.json")
MAX_ACTION_BYTES = 1024 * 1024  # 06-canonical-action.md §5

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
FORBIDDEN_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization", "x-api-key"})


class ActionInvalidError(ValueError):
    """The action can't be accepted. ``errors`` are ``{pointer, message}`` pairs."""

    def __init__(self, message: str, errors: list[dict[str, str]] | None = None) -> None:
        super().__init__(message)
        self.errors = errors or [{"pointer": "/action", "message": message}]


# ------------------------------------------------------------------ JCS (RFC 8785)


def _jcs_number(value: int | float) -> str:
    if isinstance(value, bool):
        raise TypeError("bool is not a number")
    if isinstance(value, int):
        return str(value)
    if not math.isfinite(value):
        raise ValueError("NaN and Infinity are not allowed in JSON")
    if value == 0:
        return "0"
    if value.is_integer() and abs(value) < 1e21:
        return str(int(value))
    text = repr(value)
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
        items = sorted(value.items(), key=lambda kv: kv[0].encode("utf-16-be"))
        return (
            "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + jcs(v) for k, v in items) + "}"
        )
    raise TypeError(f"not a JSON value: {type(value).__name__}")


# ------------------------------------------------------------------ schema validation


@lru_cache(maxsize=1)
def action_schema() -> dict[str, Any]:
    schema: dict[str, Any] = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return schema


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    return Draft202012Validator(action_schema())


def _pointer(path: Any) -> str:
    parts = [str(p).replace("~", "~0").replace("/", "~1") for p in path]
    return "/action" + ("/" + "/".join(parts) if parts else "")


def validate_action(action: Any) -> dict[str, Any]:
    """Check the proposed action against action.schema.json; raise with JSON pointers."""
    if not isinstance(action, dict):
        raise ActionInvalidError("action must be an object")
    errors = sorted(_validator().iter_errors(action), key=lambda e: list(e.absolute_path))
    if errors:
        raise ActionInvalidError(
            "action does not match the canonical action schema",
            [{"pointer": _pointer(e.absolute_path), "message": e.message} for e in errors[:20]],
        )
    return action


# ------------------------------------------------------------------ normalisation


def _apply_defaults(params: dict[str, Any], param_schema: dict[str, Any]) -> dict[str, Any]:
    out = dict(params)
    for name, prop in param_schema.get("properties", {}).items():
        if name not in out and "default" in prop:
            out[name] = copy.deepcopy(prop["default"])
    return out


def normalise_relative_path(path: str) -> str:
    if "\x00" in path:
        raise ActionInvalidError("NUL byte in path", [_err("/action/target/path", "NUL byte")])
    candidate = path.replace("\\", "/")
    if candidate.startswith("/"):
        raise ActionInvalidError(
            "path must be relative to its root",
            [_err("/action/target/path", "absolute paths are not allowed")],
        )
    norm = posixpath.normpath(candidate)
    if norm == ".." or norm.startswith("../"):
        raise ActionInvalidError(
            "path escapes its root", [_err("/action/target/path", "escapes the root")]
        )
    return "" if norm == "." else norm


def normalise_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise ActionInvalidError("invalid URL", [_err("/action/target/url", str(exc))]) from exc
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise ActionInvalidError("URL has no host", [_err("/action/target/url", "no host")])
    if parts.username or parts.password:
        raise ActionInvalidError(
            "credentials in URL are not allowed",
            [_err("/action/target/url", "credentials in URL; use credential_ref")],
        )
    netloc = host if port in (None, DEFAULT_PORTS.get(scheme)) else f"{host}:{port}"
    path = parts.path or "/"
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def _err(pointer: str, message: str) -> dict[str, str]:
    return {"pointer": pointer, "message": message}


def _check_parameters(action_type: str, params: dict[str, Any]) -> None:
    """Sanitisation beyond the schema (5.1.5): defence in depth for credential leaks."""
    if action_type == "api_call":
        for name in params.get("headers", {}):
            if name.lower() in FORBIDDEN_HEADERS:
                raise ActionInvalidError(
                    "auth headers are forbidden; use credential_ref",
                    [_err(f"/action/parameters/headers/{name}", "auth headers are forbidden")],
                )


def normalise(action: dict[str, Any], tenant_id: str, agent_id: str) -> dict[str, Any]:
    """Return the hashed payload for a schema-validated action (06 §3)."""
    target = dict(action["target"])
    if target["kind"] == "file":
        target["path"] = normalise_relative_path(target["path"])
    elif target["kind"] == "http":
        target["url"] = normalise_url(target["url"])

    defs = action_schema()["$defs"]
    params = _apply_defaults(action["parameters"], defs[PARAM_DEFS[action["type"]]])
    if action["type"] == "api_call" and "headers" in params:
        params["headers"] = {k.lower(): v for k, v in params["headers"].items()}
    _check_parameters(action["type"], params)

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


def resource_string(action_type: str, target: dict[str, Any], params: dict[str, Any]) -> str:
    """Unified resource string (08-policy-language.md §2) of a normalised target."""
    kind = target["kind"]
    if kind == "file":
        return f"file:{target['root']}:{target['path']}"
    if kind == "terminal":
        return f"terminal:{target['sandbox']}"
    if kind == "database":
        return f"database:{target['connection']}"
    if kind == "http":
        parts = urlsplit(target["url"])
        return f"http:{parts.scheme}://{parts.netloc}{parts.path or '/'}"
    if kind == "git":
        return f"git:{target['repo']}:{params.get('branch') or '*'}"
    return f"other:{target['resource']}"


@dataclass(frozen=True)
class CanonicalAction:
    """A validated, normalised action ready to be stored and evaluated."""

    hashed_payload: dict[str, Any]
    action_hash: str
    resource: str
    context: dict[str, Any]

    @property
    def type(self) -> str:
        return str(self.hashed_payload["type"])


def canonicalise(action: Any, tenant_id: str, agent_id: str) -> CanonicalAction:
    """Validate, normalise and hash a proposed action. Raises :class:`ActionInvalidError`."""
    validated = validate_action(action)
    payload = normalise(validated, tenant_id, agent_id)
    if len(jcs(payload).encode("utf-8")) > MAX_ACTION_BYTES:
        raise ActionInvalidError("action too large")
    resource = resource_string(payload["type"], payload["target"], payload["parameters"])
    return CanonicalAction(
        hashed_payload=payload,
        action_hash=action_hash(payload),
        resource=resource,
        context=dict(validated.get("context") or {}),
    )
