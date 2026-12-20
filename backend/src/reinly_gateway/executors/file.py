"""File executor (10.2.1, 10.2.2): read, write, modify and delete inside registered roots.

Path safety does not rely on string checks alone. Every path is walked one component at a
time from an open descriptor of the root, with ``O_NOFOLLOW`` and ``O_DIRECTORY``, so a
symlink anywhere on the way (planted before or swapped in during the operation) makes the
open fail instead of leaving the root. ``..``, absolute paths, NUL bytes and the root
itself as a target are refused up front. Recursive deletes use ``shutil.rmtree`` with a
directory descriptor, which does not follow symlinks.
"""

from __future__ import annotations

import base64
import contextlib
import errno
import os
import posixpath
import secrets
import shutil
import stat
from collections.abc import Iterator
from typing import Any

from reinly_gateway.executors.base import (
    ExecutionContext,
    Outcome,
    Refused,
    Unavailable,
    now,
)
from reinly_gateway.executors.patch import PatchError, apply_patch

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
MAX_COMPONENTS = 128


def split_relative(path: str) -> list[str]:
    """Validated components of a root-relative path. Raises Refused."""
    if not path or "\x00" in path or path.startswith(("/", "\\")) or "\\" in path:
        raise Refused("path must be relative to the root, without backslashes or NUL")
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise Refused("'..' is not allowed in paths")
    if not parts:
        raise Refused("the root itself can't be the target")
    if len(parts) > MAX_COMPONENTS:
        raise Refused("path too deep")
    return parts


@contextlib.contextmanager
def open_parent(root: str, parts: list[str], *, create: bool = False) -> Iterator[int]:
    """Yield a descriptor of the directory holding ``parts[-1]``, never leaving ``root``."""
    fds = [os.open(root, DIR_FLAGS)]
    try:
        for name in parts[:-1]:
            try:
                fd = os.open(name, DIR_FLAGS, dir_fd=fds[-1])
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(name, 0o750, dir_fd=fds[-1])
                fd = os.open(name, DIR_FLAGS, dir_fd=fds[-1])
            except OSError as error:
                if error.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise Refused(f"{name!r} is a symlink or not a directory") from error
                raise
            fds.append(fd)
        yield fds[-1]
    finally:
        for fd in reversed(fds):
            os.close(fd)


def _read_all(fd: int, limit: int) -> tuple[bytes, bool]:
    chunks, size = [], 0
    while size <= limit:
        chunk = os.read(fd, min(65536, limit + 1 - size))
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    data = b"".join(chunks)
    return data[:limit], len(data) > limit


def _write_atomic(dir_fd: int, name: str, data: bytes, *, replace: bool) -> None:
    """Write via a temporary file in the same directory, then rename over the target."""
    temp = f".reinly-{secrets.token_hex(8)}.tmp"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640, dir_fd=dir_fd)
    try:
        with os.fdopen(fd, "wb", closefd=True) as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if not replace:
            try:
                os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise Refused("the file exists and overwrite is false")
        else:
            try:
                existing = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except FileNotFoundError:
                existing = None
            if existing is not None and not stat.S_ISREG(existing.st_mode):
                raise Refused("only regular files can be overwritten")
        os.rename(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp, dir_fd=dir_fd)
        raise


def _decode_content(params: dict[str, Any]) -> bytes:
    content = str(params.get("content", ""))
    if params.get("encoding", "utf-8") == "base64":
        try:
            return base64.b64decode(content, validate=True)
        except ValueError as error:
            raise Refused("content is not valid base64") from error
    return content.encode("utf-8")


class FileExecutor:
    types = frozenset({"file_read", "file_write", "file_modify", "file_delete"})

    async def execute(self, context: ExecutionContext) -> Outcome:
        import asyncio

        return await asyncio.to_thread(self._run, context)

    def _root(self, context: ExecutionContext) -> str:
        name = str(context.target.get("root", ""))
        root = context.settings.file_roots.get(name)
        if not root:
            raise Unavailable(f"file root {name!r} is not configured on the gateway")
        real = os.path.realpath(root)
        if not os.path.isdir(real):
            raise Unavailable(f"file root {name!r} does not exist")
        return real

    def _run(self, context: ExecutionContext) -> Outcome:
        started = now()
        root = self._root(context)
        parts = split_relative(str(context.target.get("path", "")))
        name = parts[-1]
        params = context.parameters
        try:
            result = self._operate(context.type, root, parts, name, params)
        except (Refused, Unavailable):
            raise
        except FileNotFoundError:
            return Outcome("failed", started, now(), {"error": "not found"},
                           error_code="EXECUTION_FAILED")  # fmt: skip
        except PatchError as error:
            return Outcome("failed", started, now(), {"error": f"patch does not apply: {error}"},
                           error_code="EXECUTION_FAILED")  # fmt: skip
        except OSError as error:
            if error.errno == errno.ELOOP:
                raise Refused("the target is a symlink") from error
            return Outcome("failed", started, now(), {"error": os.strerror(error.errno or 0)},
                           error_code="EXECUTION_FAILED")  # fmt: skip
        return Outcome("succeeded", started, now(), result)

    def _operate(
        self, kind: str, root: str, parts: list[str], name: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        if kind == "file_read":
            limit = int(params.get("max_bytes", 1_048_576))
            with open_parent(root, parts) as dir_fd:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise Refused("only regular files can be read")
                    data, truncated = _read_all(fd, limit)
                finally:
                    os.close(fd)
            if params.get("encoding", "utf-8") == "base64":
                content = base64.b64encode(data).decode()
            else:
                content = data.decode("utf-8", errors="replace")
            return {"content": content, "bytes": len(data), "truncated": truncated}
        if kind == "file_write":
            data = _decode_content(params)
            with open_parent(root, parts, create=bool(params.get("create_dirs"))) as dir_fd:
                _write_atomic(dir_fd, name, data, replace=bool(params.get("overwrite")))
            return {"bytes_written": len(data)}
        if kind == "file_modify":
            with open_parent(root, parts) as dir_fd:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise Refused("only regular files can be modified")
                    data, truncated = _read_all(fd, 16 * 1_048_576)
                finally:
                    os.close(fd)
                if truncated:
                    raise Refused("file too large to patch")
                updated = apply_patch(data.decode("utf-8"), str(params.get("patch", "")))
                _write_atomic(dir_fd, name, updated.encode("utf-8"), replace=True)
            return {"bytes_written": len(updated.encode("utf-8"))}
        if kind == "file_delete":
            with open_parent(root, parts) as dir_fd:
                info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    if not params.get("recursive"):
                        os.rmdir(name, dir_fd=dir_fd)
                    else:
                        shutil.rmtree(name, dir_fd=dir_fd)
                else:
                    os.unlink(name, dir_fd=dir_fd)  # a symlink is removed, never followed
            return {"deleted": posixpath.join(*parts)}
        raise Unavailable(f"{kind} is not a file action")
