"""Git executor (10.2.8): commit and push on registered working copies.

* Only repositories configured on the gateway (``repos``); paths to stage must be relative,
  inside the working copy, and can't use pathspec magic.
* ``git_commit`` switches to the branch (it must exist) and commits as the gateway's author.
* ``git_push`` pushes the branch to the remote. A force push to a protected branch is
  refused here even if it was approved (defence in depth; the default policy pack denies
  it too), unless the repository allows it. Force pushes use ``--force-with-lease``.
* Remote credentials come from the vault (``git`` / repo name) and reach git through
  ``GIT_ASKPASS`` in the environment, never in arguments or the remote URL.
* git runs with a cleared environment, no hooks, no prompts and a timeout.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import stat
import tempfile
from typing import Any

from reinly_gateway.config import RepoConfig
from reinly_gateway.executors.base import (
    ExecutionContext,
    Outcome,
    Refused,
    Unavailable,
    cut,
    now,
)

BRANCH = re.compile(r"^(?!-)(?!.*\.\.)(?!.*//)(?!.*@\{)[A-Za-z0-9._/-]{1,255}(?<!\.lock)(?<!/)$")
REMOTE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
MAX_OUTPUT = 65536
ASKPASS = (
    '#!/bin/sh\ncase "$1" in Username*) echo "x-access-token";; '
    '*) echo "$REINLY_GIT_SECRET";; esac\n'
)


def _protected(branch: str, patterns: list[str]) -> bool:
    for pattern in patterns:
        regex = "^" + re.escape(pattern).replace(r"\*", ".*") + "$"
        if re.match(regex, branch):
            return True
    return False


def _paths(repo: str, paths: list[Any]) -> list[str]:
    out = []
    for raw in paths:
        path = str(raw)
        if not path or path.startswith(("/", ":", "-")) or "\x00" in path:
            raise Refused(f"path {path!r} is not allowed")
        if ".." in path.split("/"):
            raise Refused("'..' is not allowed in paths")
        full = os.path.realpath(os.path.join(repo, path))
        if os.path.commonpath([full, repo]) != repo:
            raise Refused(f"path {path!r} leaves the repository")
        out.append(path)
    return out


class GitExecutor:
    types = frozenset({"git_commit", "git_push"})

    async def execute(self, context: ExecutionContext) -> Outcome:
        name = str(context.target.get("repo", ""))
        config: RepoConfig | None = context.settings.repos.get(name)
        if config is None:
            raise Unavailable(f"repository {name!r} is not configured on the gateway")
        repo = os.path.realpath(config.path)
        if not os.path.isdir(os.path.join(repo, ".git")):
            raise Unavailable(f"repository {name!r} has no working copy on the gateway")
        params = context.parameters
        branch = str(params.get("branch", ""))
        if not BRANCH.match(branch):
            raise Refused(f"branch name {branch!r} is not allowed")
        timeout = context.settings.max_execution_s
        started = now()
        if context.type == "git_commit":
            steps = [["switch", branch]]
            paths = _paths(repo, list(params.get("paths") or []))
            steps.append(["add", "--", *paths] if paths else ["add", "--all"])
            steps.append([
                "-c", f"user.name={config.author_name}", "-c", f"user.email={config.author_email}",
                "commit", "--no-verify", "-m", str(params.get("message", "")),
            ])  # fmt: skip
            steps.append(["rev-parse", "HEAD"])
            return await self._run(repo, steps, {}, timeout, started)
        remote = str(params.get("remote", "origin"))
        if not REMOTE.match(remote):
            raise Refused(f"remote {remote!r} is not allowed")
        force = bool(params.get("force"))
        if (
            force
            and _protected(branch, config.protected_branches)
            and not (config.allow_force_push_protected)
        ):
            raise Refused(f"force push to protected branch {branch!r} is refused by the gateway")
        secret = await self._secret(context, name)
        push = ["push", "--porcelain"]
        if force:
            push.append("--force-with-lease")
        push += ["--", remote, f"refs/heads/{branch}:refs/heads/{branch}"]
        return await self._run(repo, [push], {"REINLY_GIT_SECRET": secret} if secret else {},
                               timeout, started)  # fmt: skip

    @staticmethod
    async def _secret(context: ExecutionContext, name: str) -> str | None:
        try:
            return await context.credential("git", name)
        except Unavailable:
            return None  # e.g. a local remote; the push fails if the remote needs auth

    async def _run(
        self, repo: str, steps: list[list[str]], extra_env: dict[str, str], timeout: int,
        started: Any,
    ) -> Outcome:  # fmt: skip
        outputs: list[str] = []
        with tempfile.TemporaryDirectory(prefix="reinly-git-") as scratch:
            askpass = os.path.join(scratch, "askpass.sh")
            with open(askpass, "w", encoding="utf-8") as handle:
                handle.write(ASKPASS)
            os.chmod(askpass, stat.S_IRWXU)
            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": scratch, "LANG": "C.UTF-8",
                "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": askpass, "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull, **extra_env,
            }  # fmt: skip
            for args in steps:
                command = ["git", "-C", repo, "-c", "core.hooksPath=/dev/null", *args]
                try:
                    process = await asyncio.create_subprocess_exec(
                        *command, env=env, stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    )  # fmt: skip
                except FileNotFoundError as error:
                    raise Unavailable("git is not installed on the gateway") from error
                try:
                    out, err = await asyncio.wait_for(process.communicate(), timeout)
                except asyncio.CancelledError:
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                    raise
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                    return Outcome("timeout", started, now(), {"output": outputs},
                                   error_code="EXECUTION_TIMEOUT")  # fmt: skip
                text, _ = cut(out + err, MAX_OUTPUT)
                outputs.append(text)
                if process.returncode != 0:
                    return Outcome("failed", started, now(),
                                   {"output": outputs, "failed_step": args[0]},
                                   exit_code=process.returncode,
                                   error_code="EXECUTION_FAILED")  # fmt: skip
        result: dict[str, Any] = {"output": outputs}
        if steps[-1][:1] == ["rev-parse"]:
            result["commit"] = outputs[-1].strip()
        return Outcome("succeeded", started, now(), result, exit_code=0)
