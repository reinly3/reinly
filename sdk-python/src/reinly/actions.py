"""Typed actions (12.1.4): build a valid action without remembering the JSON schema.

Every helper returns an :class:`Action`. ``Action.to_dict()`` gives the wire format of
``schemas/action.schema.json`` (schema_version 1.0). Parameters that are ``None`` are left
out, so the server's defaults apply.

    from reinly import actions
    actions.file_delete("workspace", "build", recursive=True)
    actions.terminal(["pytest", "-q"])
    actions.db_query("app_db", "SELECT * FROM users WHERE id = $1", params=[42])
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = "1.0"
ACTION_TYPES = frozenset(
    {
        "file_read",
        "file_write",
        "file_modify",
        "file_delete",
        "terminal_exec",
        "db_query",
        "db_write",
        "api_call",
        "git_commit",
        "git_push",
        "other",
    }
)


def _clean(values: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in values.items() if v is not None}


@dataclass(frozen=True)
class Action:
    type: str
    target: dict[str, Any]
    parameters: dict[str, Any] = field(default_factory=dict)
    context: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.type not in ACTION_TYPES:
            raise ValueError(f"unknown action type {self.type!r}")
        if not isinstance(self.target, dict) or "kind" not in self.target:
            raise ValueError("target must be a mapping with a 'kind'")

    def with_context(self, **context: Any) -> Action:
        """A copy with more context (informational only: never hashed, never trusted)."""
        return Action(self.type, self.target, self.parameters, {**self.context, **_clean(context)})

    def to_dict(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "type": self.type,
            "target": dict(self.target),
            "parameters": dict(self.parameters),
        }
        if self.context:
            body["context"] = dict(self.context)
        return body

    @property
    def resource(self) -> str:
        """A short human description, for logs and error messages."""
        target = self.target
        root = f"{target['root']}:" if "root" in target else ""
        for key in ("path", "url", "connection", "repo", "sandbox", "resource"):
            if key in target:
                return f"{target['kind']}:{root}{target[key]}"
        return str(target.get("kind"))


# ------------------------------------------------------------------ files


def file_read(
    root: str, path: str, *, encoding: str | None = None, max_bytes: int | None = None
) -> Action:
    return Action(
        "file_read",
        {"kind": "file", "root": root, "path": path},
        _clean({"encoding": encoding, "max_bytes": max_bytes}),
    )


def file_write(
    root: str,
    path: str,
    content: str,
    *,
    encoding: str | None = None,
    overwrite: bool | None = None,
    create_dirs: bool | None = None,
) -> Action:
    params = _clean(
        {
            "content": content,
            "encoding": encoding,
            "overwrite": overwrite,
            "create_dirs": create_dirs,
        }
    )
    return Action("file_write", {"kind": "file", "root": root, "path": path}, params)


def file_modify(root: str, path: str, patch: str) -> Action:
    """``patch`` is a unified diff; the gateway applies it strictly (no fuzz)."""
    return Action("file_modify", {"kind": "file", "root": root, "path": path}, {"patch": patch})


def file_delete(root: str, path: str, *, recursive: bool | None = None) -> Action:
    return Action(
        "file_delete",
        {"kind": "file", "root": root, "path": path},
        _clean({"recursive": recursive}),
    )


# ------------------------------------------------------------------ terminal


def terminal(
    argv: list[str] | None = None,
    *,
    shell: str | None = None,
    sandbox: str = "default",
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    stdin: str | None = None,
    timeout_seconds: int | None = None,
) -> Action:
    """Prefer ``argv``; a ``shell`` string scores higher and many sandboxes refuse it."""
    if (argv is None) == (shell is None):
        raise ValueError("give exactly one of argv or shell")
    params = _clean(
        {
            "argv": list(argv) if argv is not None else None,
            "shell": shell,
            "cwd": cwd,
            "env": env,
            "stdin": stdin,
            "timeout_seconds": timeout_seconds,
        }
    )
    return Action("terminal_exec", {"kind": "terminal", "sandbox": sandbox}, params)


# ------------------------------------------------------------------ databases


def db_query(
    connection: str,
    sql: str,
    *,
    params: list[Any] | None = None,
    max_rows: int | None = None,
    timeout_seconds: int | None = None,
) -> Action:
    return Action(
        "db_query",
        {"kind": "database", "connection": connection},
        _clean(
            {"sql": sql, "params": params, "max_rows": max_rows, "timeout_seconds": timeout_seconds}
        ),
    )


def db_write(
    connection: str,
    sql: str,
    *,
    params: list[Any] | None = None,
    timeout_seconds: int | None = None,
) -> Action:
    return Action(
        "db_write",
        {"kind": "database", "connection": connection},
        _clean({"sql": sql, "params": params, "timeout_seconds": timeout_seconds}),
    )


# ------------------------------------------------------------------ http


def api_call(
    url: str,
    method: str = "GET",
    *,
    headers: dict[str, str] | None = None,
    body: Any = None,
    body_encoding: str | None = None,
    credential_ref: str | None = None,
    timeout_seconds: int | None = None,
) -> Action:
    """``credential_ref`` names a credential the gateway holds; never pass secrets here."""
    params = _clean(
        {
            "method": method.upper(),
            "headers": headers,
            "body": body,
            "body_encoding": body_encoding,
            "credential_ref": credential_ref,
            "timeout_seconds": timeout_seconds,
        }
    )
    return Action("api_call", {"kind": "http", "url": url}, params)


# ------------------------------------------------------------------ git


def git_commit(repo: str, branch: str, message: str, *, paths: list[str] | None = None) -> Action:
    return Action(
        "git_commit",
        {"kind": "git", "repo": repo},
        _clean({"branch": branch, "message": message, "paths": paths}),
    )


def git_push(
    repo: str, branch: str, *, remote: str | None = None, force: bool | None = None
) -> Action:
    return Action(
        "git_push",
        {"kind": "git", "repo": repo},
        _clean({"branch": branch, "remote": remote, "force": force}),
    )


# ------------------------------------------------------------------ anything else


def other(resource: str, operation: str, arguments: dict[str, Any] | None = None) -> Action:
    """Tools with no specific type (an MCP tool, a SaaS call). Always advisory or reviewed."""
    return Action(
        "other",
        {"kind": "other", "resource": resource},
        _clean({"operation": operation, "arguments": arguments}),
    )
