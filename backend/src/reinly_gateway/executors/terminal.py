"""Terminal executor (10.2.3, 10.2.4, 10.2.9).

Commands run in a **sandbox profile** named by the action's target. Before anything runs,
the command is checked again at execution time (10.2.4):

* shell strings only where the profile allows them;
* never: piping into an interpreter, obfuscation (base64/eval/escapes, unparseable input),
  privilege escalation (sudo, su, doas, ...);
* the program must not be in ``denied_commands`` and, if ``allowed_commands`` is set, must
  be in it.

Runners:

* ``docker`` (the default, and the only one allowed outside local/test): a throwaway
  container with no network, read-only root filesystem, no capabilities,
  ``no-new-privileges``, a non-root user, and CPU, memory and process limits. The profile's
  working directory is the only mount.
* ``local``: a child process with a cleared environment, resource limits (CPU time,
  memory, processes, file size) and its own process group. It is **not** a security
  boundary and exists for development only.

Every run has a timeout (the action's, capped by the profile); on timeout the whole process
group (or container) is killed. stdout and stderr are captured up to the profile's limit.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import posixpath
import secrets
import shlex
import signal
from typing import Any

from reinly_gateway.config import SandboxProfile
from reinly_gateway.executors.base import (
    ExecutionContext,
    Outcome,
    Refused,
    Status,
    Unavailable,
    cut,
    now,
)
from reinly_server.risk.features import RiskContext, extract

ALWAYS_REFUSED = ("cmd.pipe_to_shell", "cmd.obfuscation", "cmd.has_privilege")
SAFE_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
BLOCKED_ENV_PREFIXES = ("LD_", "DYLD_", "PYTHON", "BASH_ENV", "ENV", "IFS", "PATH")
SANDBOX_USER = "65534:65534"  # nobody


def check_command(profile: SandboxProfile, params: dict[str, Any]) -> list[str]:
    """The argv to run (shell strings become [/bin/sh, -c, ...]). Raises Refused."""
    features = extract(
        RiskContext(type="terminal_exec", target={"kind": "terminal"}, parameters=params,
                    resource="terminal")
    )  # fmt: skip
    for name in ALWAYS_REFUSED:
        if name in features:
            raise Refused(f"command refused at execution time: {features[name].evidence}")
    if "shell" in params:
        if not profile.allow_shell:
            raise Refused("shell strings are not allowed in this sandbox; send argv")
        text = str(params["shell"])
        try:
            programs = [posixpath.basename(w[0]) for w in _simple_commands(text) if w]
        except ValueError as error:
            raise Refused("the shell string can't be parsed") from error
        argv = ["/bin/sh", "-c", text]
    else:
        argv = [str(a) for a in params.get("argv", [])]
        if not argv:
            raise Refused("empty command")
        programs = [posixpath.basename(argv[0])]
    for program in programs:
        if program in profile.denied_commands:
            raise Refused(f"{program!r} is denied in this sandbox")
        if profile.allowed_commands is not None and program not in profile.allowed_commands:
            raise Refused(f"{program!r} is not in this sandbox's allowed commands")
    return argv


def _simple_commands(text: str) -> list[list[str]]:
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|<>()")
    lexer.whitespace_split = True
    commands: list[list[str]] = [[]]
    for token in lexer:
        if token and set(token) <= set(";&|()"):
            commands.append([])
        elif token in ("<", ">", ">>"):
            continue
        else:
            commands[-1].append(token)
    return [c for c in commands if c]


def _env(params: dict[str, Any], home: str) -> dict[str, str]:
    env = dict(SAFE_ENV, HOME=home)
    for key, value in dict(params.get("env") or {}).items():
        if not key or key.upper().startswith(BLOCKED_ENV_PREFIXES) or "=" in key:
            raise Refused(f"environment variable {key!r} is not allowed")
        env[str(key)] = str(value)
    return env


def _workdir(profile: SandboxProfile, cwd: str | None) -> tuple[str, str]:
    """(host directory, path inside the sandbox). cwd must stay inside the workdir."""
    base = os.path.realpath(profile.workdir)
    if not os.path.isdir(base):
        raise Unavailable("the sandbox working directory does not exist")
    if not cwd:
        return base, "/work"
    if cwd.startswith("/") or ".." in cwd.split("/") or "\x00" in cwd:
        raise Refused("cwd must be relative to the sandbox and must not contain '..'")
    host = os.path.realpath(os.path.join(base, cwd))
    if os.path.commonpath([host, base]) != base or not os.path.isdir(host):
        raise Refused("cwd is outside the sandbox or does not exist")
    return host, posixpath.join("/work", cwd)


def docker_command(
    profile: SandboxProfile, argv: list[str], env: dict[str, str], inner_dir: str, name: str
) -> list[str]:
    base = os.path.realpath(profile.workdir)
    mount = f"type=bind,source={base},target=/work" + (
        ",readonly" if profile.read_only_workdir else ""
    )
    command = [
        "docker", "run", "--rm", "--name", name, "--init",
        "--network", "bridge" if profile.network else "none",
        "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",  # noqa: S108 - inside the container
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", SANDBOX_USER,
        "--memory", f"{profile.memory_mb}m", "--memory-swap", f"{profile.memory_mb}m",
        "--pids-limit", str(profile.max_processes), "--cpus", "1",
        "--ulimit", f"cpu={profile.cpu_seconds}",
        "--mount", mount, "--workdir", inner_dir, "-i",
    ]  # fmt: skip
    for key, value in env.items():
        command += ["--env", f"{key}={value}"]
    return [*command, profile.image, *argv]


def _limits(profile: SandboxProfile) -> Any:
    def apply() -> None:  # runs in the child before exec
        import resource

        memory = profile.memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_CPU, (profile.cpu_seconds, profile.cpu_seconds))
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        resource.setrlimit(resource.RLIMIT_NPROC, (profile.max_processes, profile.max_processes))
        resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    return apply


async def _read_capped(stream: asyncio.StreamReader | None, limit: int) -> tuple[bytes, bool]:
    """Read everything (so the child never blocks on a full pipe), keep the first ``limit``."""
    if stream is None:
        return b"", False
    data = bytearray()
    total = 0
    while chunk := await stream.read(65536):
        total += len(chunk)
        if len(data) < limit:
            data.extend(chunk[: limit - len(data)])
    return bytes(data), total > limit


class TerminalExecutor:
    types = frozenset({"terminal_exec"})

    async def execute(self, context: ExecutionContext) -> Outcome:
        name = str(context.target.get("sandbox", ""))
        profile = context.settings.sandboxes.get(name)
        if profile is None:
            raise Unavailable(f"sandbox {name!r} is not configured on the gateway")
        params = context.parameters
        argv = check_command(profile, params)
        host_dir, inner_dir = _workdir(profile, params.get("cwd"))
        timeout = min(int(params.get("timeout_seconds", 60)), profile.max_timeout_s,
                      context.settings.max_execution_s)  # fmt: skip
        container = f"reinly-{context.action_id.lower()}-{secrets.token_hex(3)}"
        if profile.runner == "docker":
            env = _env(params, "/work")
            command = docker_command(profile, argv, env, inner_dir, container)
            kwargs: dict[str, Any] = {"env": dict(SAFE_ENV)}
        else:
            env = _env(params, host_dir)
            command = argv
            kwargs = {"env": env, "cwd": host_dir, "preexec_fn": _limits(profile)}
        started = now()
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                **kwargs,
            )
        except FileNotFoundError as error:
            if profile.runner == "docker":
                raise Unavailable("docker is not available on the gateway") from error
            return Outcome("failed", started, now(), {"error": f"{argv[0]}: not found"},
                           exit_code=127, error_code="EXECUTION_FAILED")  # fmt: skip
        limit = profile.max_output_bytes
        stdin = str(params.get("stdin", "")).encode("utf-8")

        async def communicate() -> tuple[tuple[bytes, bool], tuple[bytes, bool]]:
            assert process.stdin is not None  # noqa: S101
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                process.stdin.write(stdin)
                await process.stdin.drain()
            process.stdin.close()
            out, err = await asyncio.gather(
                _read_capped(process.stdout, limit), _read_capped(process.stderr, limit)
            )
            await process.wait()
            return out, err

        try:
            (out, out_cut), (err, err_cut) = await asyncio.wait_for(communicate(), timeout)
        except asyncio.CancelledError:  # kill switch (11.8): stop the process, then report
            await self._kill(process, container if profile.runner == "docker" else None)
            raise
        except TimeoutError:
            await self._kill(process, container if profile.runner == "docker" else None)
            return Outcome("timeout", started, now(), {"error": f"timed out after {timeout}s"},
                           error_code="EXECUTION_TIMEOUT")  # fmt: skip
        stdout, _ = cut(out, limit)
        stderr, _ = cut(err, limit)
        code = process.returncode
        result = {"stdout": stdout, "stderr": stderr, "truncated": out_cut or err_cut}
        status: Status = "succeeded" if code == 0 else "failed"
        return Outcome(status, started, now(), result, exit_code=code,
                       error_code=None if code == 0 else "EXECUTION_FAILED")  # fmt: skip

    @staticmethod
    async def _kill(process: asyncio.subprocess.Process, container: str | None) -> None:
        if container:
            with contextlib.suppress(Exception):
                killer = await asyncio.create_subprocess_exec(
                    "docker", "kill", container, stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )  # fmt: skip
                await asyncio.wait_for(killer.wait(), 10)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(process.wait(), 5)
