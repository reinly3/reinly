"""Risk feature extraction (7.1.1-7.1.11, 07-risk-model.md §3).

Extractors are pure functions over the normalised action and a small context (resource
labels, registered hosts, agent statistics). Each returns ``{feature: Feature}``; a feature
that doesn't apply is absent. New extractors are registered in :data:`EXTRACTORS`.

Every feature carries **evidence** (a short, redacted reason) for the explanation.
Command and SQL analysis are lexical: they recognise the patterns in 07 §3 and lean
towards flagging (a missed danger costs more than an extra approval). They are not a
sandbox: the gateway and policies remain the enforcement.
"""

from __future__ import annotations

import ipaddress
import posixpath
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

FeatureValue = bool | int | float | str


@dataclass(frozen=True)
class Feature:
    value: FeatureValue
    evidence: str = ""


@dataclass(frozen=True)
class AgentStats:
    """Behaviour features input (7.1.11). ``None`` = not enough history to say."""

    denial_rate_1h: float | None = None
    rate_ratio_5m: float | None = None
    age_hours: float | None = None


@dataclass(frozen=True)
class RiskContext:
    type: str
    target: dict[str, Any]
    parameters: dict[str, Any]
    resource: str
    environment: str | None = None
    sensitivity: str | None = None  # only when a target or label states it
    enforcement_mode: str = "gateway"
    registered_hosts: frozenset[str] = frozenset()
    protected_branches: tuple[str, ...] = ("main", "master", "release/*")
    system_roots: frozenset[str] = frozenset({"root", "system"})  # file roots mounted at "/"
    agent: AgentStats = field(default_factory=AgentStats)


Features = dict[str, Feature]
Extractor = Callable[[RiskContext], Features]


# ====================================================================== target (7.1.3, 7.1.4)

SYSTEM_DIRS = ("etc/", "usr/", "bin/", "sbin/", "boot/", "proc/", "sys/", "var/lib/", "lib/")
SECRET_NAMES = re.compile(
    r"(^|/)(\.env(\..*)?|[^/]*\.pem|[^/]*\.key|id_rsa[^/]*|id_ed25519[^/]*|\.aws/credentials"
    r"|\.npmrc|\.pypirc|[^/]*\.kdbx|secrets\.[^/]*|\.netrc|\.git-credentials|[^/]*\.p12|[^/]*\.pfx)$",
    re.I,
)
CONFIG_NAMES = re.compile(
    r"(^|/)([^/]*\.(ya?ml|toml|ini|conf|cfg)|Dockerfile|pyproject\.toml|package\.json|setup\.cfg)$",
    re.I,
)
CI_INFRA = re.compile(
    r"(^|/)(\.github/workflows/.*|\.gitlab-ci\.yml|Jenkinsfile|[^/]*\.tf|helm/.*|k8s/.*"
    r"|kubernetes/.*|\.circleci/.*|terraform/.*)$",
    re.I,
)


def extract_target(ctx: RiskContext) -> Features:
    out: Features = {}
    if ctx.sensitivity:
        out["target.sensitivity"] = Feature(ctx.sensitivity, f"sensitivity {ctx.sensitivity}")
    if ctx.environment:
        out["target.environment"] = Feature(ctx.environment, f"environment {ctx.environment}")
    if ctx.target.get("kind") != "file":
        return out
    path = str(ctx.target.get("path", ""))
    if ctx.target.get("root") in ctx.system_roots and (path + "/").startswith(SYSTEM_DIRS):
        out["path.is_system"] = Feature(True, f"system path {path}")
    if SECRET_NAMES.search(path):
        out["path.is_secrets"] = Feature(True, f"secrets file {posixpath.basename(path)}")
    if CONFIG_NAMES.search(path):
        out["path.is_config"] = Feature(True, f"config file {posixpath.basename(path)}")
    if CI_INFRA.search(path):
        out["path.is_ci_or_infra"] = Feature(True, f"CI/infra file {path}")
    return out


# ====================================================================== command (7.1.5)

SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish", "python", "python3", "node",
                    "perl", "ruby", "php", "pwsh", "powershell"})  # fmt: skip
PRIVILEGE = frozenset({"sudo", "su", "doas", "pkexec", "runas"})
WRAPPERS = frozenset({"env", "nohup", "time", "command", "exec", "nice", "ionice", "stdbuf",
                      "timeout", "xargs", "watch"})  # fmt: skip
NETWORK = frozenset({"curl", "wget", "nc", "ncat", "netcat", "scp", "ssh", "sftp", "ftp",
                     "telnet", "rsync", "socat"})  # fmt: skip
SYSTEM_CONTROL = frozenset({"kill", "pkill", "killall", "shutdown", "reboot", "halt", "poweroff",
                            "systemctl", "service", "crontab", "chown", "mkfs", "fdisk", "iptables",
                            "useradd", "userdel", "passwd", "launchctl", "init"})  # fmt: skip
INSTALLERS = {
    "pip": {"install"}, "pip3": {"install"}, "npm": {"install", "i", "add"},
    "yarn": {"add", "install"}, "pnpm": {"add", "install", "i"}, "apt": {"install"},
    "apt-get": {"install"}, "yum": {"install"}, "dnf": {"install"}, "apk": {"add"},
    "brew": {"install"}, "gem": {"install"}, "cargo": {"install"}, "go": {"install", "get"},
    "uv": {"add", "pip"}, "poetry": {"add"}, "conda": {"install"},
}  # fmt: skip
REMOTE_SUBSTITUTION = re.compile(r"(\$\(|`)\s*(curl|wget|fetch|nc)\b")
CONTROL_OPS = frozenset({"|", "||", "&&", ";", "&", "|&", "\n"})
OBFUSCATION = [
    (re.compile(r"\bbase64\s+(-d|--decode|-D)\b"), "base64 decode"),
    (re.compile(r"\bxxd\s+-r\b"), "xxd -r"),
    (re.compile(r"(^|[\s;&|(])eval(\s|$)"), "eval"),
    (re.compile(r"\\x[0-9a-fA-F]{2}"), "hex escapes"),
    (re.compile(r"\\[0-3][0-7]{2}"), "octal escapes"),
    (re.compile(r"\bopenssl\s+enc\b.*-d\b"), "openssl decode"),
    (re.compile(r"\$\(\s*echo\s+[A-Za-z0-9+/=]{16,}"), "encoded command substitution"),
]


def _split_commands(text: str) -> tuple[list[list[str]], list[str], bool]:
    """Split a shell string into simple commands; also returns operators and parse success."""
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|<>()")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:  # unbalanced quotes: fall back to whitespace splitting
        return [text.split()], [], False
    commands: list[list[str]] = [[]]
    operators: list[str] = []
    for token in tokens:
        if token in CONTROL_OPS or token in ("(", ")"):
            operators.append(token)
            commands.append([])
        else:
            commands[-1].append(token)
    return [c for c in commands if c], operators, True


def _command_word(words: list[str]) -> tuple[str, list[str], bool]:
    """(program basename, its arguments, privileged?) skipping env vars and wrappers."""
    privileged = False
    i = 0
    while i < len(words):
        word = posixpath.basename(words[i])
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[i]):
            i += 1
            continue
        if word in PRIVILEGE:
            privileged = True
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 1  # sudo -u root ...
                if i < len(words) and words[i - 1] in ("-u", "-g"):
                    i += 1
            continue
        if word in WRAPPERS:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 1
            continue
        return word, words[i + 1 :], privileged
    return "", [], privileged


def _short_flags(args: list[str]) -> set[str]:
    return {c for a in args if a.startswith("-") and not a.startswith("--") for c in a[1:]}


def _analyse(words: list[str], out: Features, position: int, depth: int = 0) -> None:
    program, args, privileged = _command_word(words)
    if privileged:
        out["cmd.has_privilege"] = Feature(True, f"privilege escalation in command {position + 1}")
    if not program:
        return
    flags, long_flags = _short_flags(args), {a for a in args if a.startswith("--")}
    if program == "rm" and ({"r", "R"} & flags or "--recursive" in long_flags):
        out["cmd.recursive_delete"] = Feature(True, "rm -r")
    if program == "find" and "-delete" in args:
        out["cmd.recursive_delete"] = Feature(True, "find -delete")
    if program in ("rm", "git", "mv", "cp", "ln") and ("f" in flags or "--force" in long_flags):
        out["cmd.has_force_flag"] = Feature(True, f"{program} --force")
    if program in NETWORK:
        out["cmd.network_fetch"] = Feature(True, f"network tool {program}")
    if program in SYSTEM_CONTROL or (
        program == "chmod" and any(re.fullmatch(r"0?[0-7]?777|a\+rwx|o\+w", a) for a in args)
    ):
        out["cmd.system_control"] = Feature(True, f"system control {program}")
    if program == "dd" and any(a.startswith("of=/dev/") for a in args):
        out["cmd.system_control"] = Feature(True, "dd to a device")
    installs = INSTALLERS.get(program)
    if installs and args and args[0] in installs:
        out["cmd.package_install"] = Feature(True, f"{program} {args[0]}")
    # Code passed to an interpreter: look inside it too.
    if program in SHELLS and "-c" in args and depth < 2:
        index = args.index("-c")
        if index + 1 < len(args):
            code = args[index + 1]
            if program.startswith("python") and re.search(r"rmtree|os\.remove|unlink", code):
                out["cmd.recursive_delete"] = Feature(True, "deletion in python -c")
            if program in ("sh", "bash", "zsh", "dash", "ksh"):
                out.update(_shell_features(code, depth + 1))
                if REMOTE_SUBSTITUTION.search(code):
                    out["cmd.pipe_to_shell"] = Feature(True, f"{program} -c runs downloaded code")


def _shell_features(text: str, depth: int = 0) -> Features:
    out: Features = {}
    commands, operators, parsed = _split_commands(text)
    if not parsed:
        out["cmd.obfuscation"] = Feature(True, "command can't be parsed (unbalanced quotes)")
    for position, words in enumerate(commands):
        _analyse(words, out, position, depth)
    # Pipes into an interpreter: the command after a "|".
    for index, op in enumerate(operators):
        if op in ("|", "|&") and index + 1 < len(commands):
            program, args, _ = _command_word(commands[index + 1])
            if program in SHELLS and "-c" not in args:
                out["cmd.pipe_to_shell"] = Feature(True, f"pipe into {program}")
    tokens = [t for c in commands for t in c]
    for i, token in enumerate(tokens):
        if (
            token in (">", ">>")
            and i + 1 < len(tokens)
            and tokens[i + 1] not in ("/dev/null", "&1", "&2")
        ):
            out["cmd.redirect_to_path"] = Feature(True, f"redirect to {tokens[i + 1][:64]}")
    for pattern, label in OBFUSCATION:
        if pattern.search(text):
            out["cmd.obfuscation"] = Feature(True, label)
            break
    return out


def extract_command(ctx: RiskContext) -> Features:
    if ctx.type != "terminal_exec":
        return {}
    params = ctx.parameters
    if "shell" in params:
        out = _shell_features(str(params["shell"]))
        out["cmd.is_shell_string"] = Feature(True, "shell string used")
        return out
    argv = [str(a) for a in params.get("argv", [])]
    out = {}
    _analyse(argv, out, 0)
    joined = " ".join(argv)
    for pattern, label in OBFUSCATION:
        if pattern.search(joined):
            out["cmd.obfuscation"] = Feature(True, label)
            break
    return out


# ====================================================================== sql (7.1.6)

_SQL_STRINGS = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|\$([A-Za-z_]*)\$.*?\$\1\$", re.S)
_SQL_COMMENTS = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)
WRITE_KINDS = frozenset({"INSERT", "UPDATE", "DELETE", "MERGE", "CREATE", "ALTER", "DROP",
                         "TRUNCATE", "RENAME", "GRANT", "REVOKE", "COPY", "CALL"})  # fmt: skip
DDL_KINDS = frozenset({"CREATE", "ALTER", "DROP", "TRUNCATE", "RENAME"})
TRIVIAL_WHERE = re.compile(r"\bWHERE\s+(1\s*=\s*1|TRUE|'1'\s*=\s*'1')\s*($|;|\bRETURNING\b)", re.I)


def sql_statements(sql: str) -> list[str]:
    cleaned = _SQL_STRINGS.sub("''", _SQL_COMMENTS.sub(" ", sql))
    return [s.strip() for s in cleaned.split(";") if s.strip()]


def statement_kind(statement: str) -> str:
    """Main verb; for ``WITH`` the first verb outside parentheses after the CTEs."""
    words: list[str] = re.findall(r"[A-Za-z_]+|[()]", statement)
    if not words:
        return "OTHER"
    first = words[0].upper()
    if first != "WITH":
        return first
    depth = 0
    for word in words[1:]:
        if word == "(":
            depth += 1
        elif word == ")":
            depth -= 1
        elif depth == 0 and word.upper() in ("SELECT", "INSERT", "UPDATE", "DELETE", "MERGE"):
            return word.upper()
    return "OTHER"


def extract_sql(ctx: RiskContext) -> Features:
    if ctx.type not in ("db_query", "db_write"):
        return {}
    out: Features = {}
    statements = sql_statements(str(ctx.parameters.get("sql", "")))
    if len(statements) > 1:
        out["sql.statement_count_gt_one"] = Feature(True, f"{len(statements)} statements")
    for statement in statements:
        kind = statement_kind(statement)
        upper = statement.upper()
        if kind in DDL_KINDS:
            out["sql.is_ddl"] = Feature(True, kind)
        if kind in ("DROP", "TRUNCATE"):
            out["sql.drop_or_truncate"] = Feature(True, kind)
        no_where = not re.search(r"\bWHERE\b", upper) or bool(TRIVIAL_WHERE.search(statement))
        if kind == "UPDATE" and no_where:
            out["sql.update_without_where"] = Feature(True, "UPDATE without a real WHERE")
        if kind == "DELETE" and no_where:
            out["sql.delete_without_where"] = Feature(True, "DELETE without a real WHERE")
        if kind in ("GRANT", "REVOKE") or re.match(r"^(CREATE|ALTER|DROP)\s+(ROLE|USER)\b", upper):
            out["sql.grant_or_revoke"] = Feature(True, "permission change")
        if ctx.type == "db_query" and kind in WRITE_KINDS:
            out["sql.write_in_db_query"] = Feature(True, f"{kind} sent as db_query")
    return out


# ====================================================================== http (7.1.7)

MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})
SENSITIVE_PATHS = re.compile(
    r"/(payments?|charges?|refunds?|payouts?|transfers?|invoices?|billing|oauth2?|token|tokens"
    r"|auth|login|password|api[-_]?keys?|secrets?|admin|users/[^/]+/roles|roles|permissions)(/|$)",
    re.I,
)
INTERNAL_NAMES = re.compile(
    r"(^localhost$|\.localhost$|\.internal$|\.local$|^metadata(\.|$))", re.I
)


def extract_http(ctx: RiskContext) -> Features:
    if ctx.type != "api_call":
        return {}
    out: Features = {}
    method = str(ctx.parameters.get("method", "GET")).upper()
    if method in MUTATING:
        out["http.is_mutating"] = Feature(True, method)
    if method == "DELETE":
        out["http.is_delete"] = Feature(True, "DELETE")
    parts = urlsplit(str(ctx.target.get("url", "")))
    host = (parts.hostname or "").lower()
    if host and host not in ctx.registered_hosts:
        out["http.host_unregistered"] = Feature(True, f"host {host} not registered")
    try:
        address = ipaddress.ip_address(host)
        private = not address.is_global
    except ValueError:
        private = bool(INTERNAL_NAMES.search(host))  # no DNS lookup here; the gateway checks
    if private:
        out["http.private_address"] = Feature(True, f"internal address {host}")
    if SENSITIVE_PATHS.search(parts.path or "/"):
        out["http.sensitive_endpoint"] = Feature(True, f"sensitive path {parts.path[:64]}")
    return out


# ====================================================================== git


def _branch_matches(branch: str, patterns: tuple[str, ...]) -> bool:
    for pattern in patterns:
        regex = "^" + re.escape(pattern).replace(r"\*", ".*") + "$"
        if re.match(regex, branch):
            return True
    return False


def extract_git(ctx: RiskContext) -> Features:
    if ctx.type not in ("git_commit", "git_push"):
        return {}
    out: Features = {}
    if ctx.parameters.get("force"):
        out["git.force"] = Feature(True, "force push")
    branch = str(ctx.parameters.get("branch", ""))
    if branch and _branch_matches(branch, ctx.protected_branches):
        out["git.protected_branch"] = Feature(True, f"protected branch {branch}")
    return out


# ============================================================ scope and impact (7.1.8, 7.1.10)


def extract_scope(ctx: RiskContext) -> Features:
    out: Features = {}
    params = ctx.parameters
    if ctx.type == "file_delete" and params.get("recursive"):
        out["scope.recursive"] = Feature(True, "recursive delete")
    if ctx.type == "file_write" and params.get("overwrite"):
        out["scope.overwrites"] = Feature(True, "overwrite allowed")
    for name in ("estimated_items", "estimated_rows"):
        if isinstance(params.get(name), int):  # supplied by the gateway when it knows
            out[f"scope.{name}"] = Feature(int(params[name]), f"{params[name]} {name[10:]}")
    return out


def extract_impact(ctx: RiskContext, found: Features) -> Features:
    """Irreversibility (runs last, from what the other extractors found).

    Only for changes nothing in Reinly can undo and that the worked examples treat as
    such: destructive SQL, or a caller (the gateway) stating it with ``irreversible``.
    File deletes, ``rm -r`` and force pushes have their own, larger rules; adding this
    one on top would double count them (07 §6).
    """
    reasons = []
    if "sql.drop_or_truncate" in found or "sql.delete_without_where" in found:
        reasons.append("destructive SQL")
    if "sql.update_without_where" in found:
        reasons.append("UPDATE of every row")
    if ctx.parameters.get("irreversible") is True:
        reasons.append("marked irreversible")
    return {"impact.irreversible": Feature(True, "; ".join(reasons))} if reasons else {}


# ====================================================================== behaviour (7.1.11)


def extract_behaviour(ctx: RiskContext) -> Features:
    out: Features = {}
    stats = ctx.agent
    if stats.denial_rate_1h is not None:
        out["agent.denial_rate_1h"] = Feature(
            round(stats.denial_rate_1h, 3), "denials in the last hour"
        )
    if stats.rate_ratio_5m is not None:
        out["agent.rate_ratio_5m"] = Feature(round(stats.rate_ratio_5m, 2), "actions vs usual rate")
    if stats.age_hours is not None:
        out["agent.age_hours"] = Feature(round(stats.age_hours, 2), "hours since registration")
    if ctx.enforcement_mode == "advisory":
        out["agent.is_advisory"] = Feature(True, "advisory mode")
    return out


EXTRACTORS: list[Extractor] = [
    extract_target,
    extract_command,
    extract_sql,
    extract_http,
    extract_git,
    extract_scope,
    extract_behaviour,
]

# Every feature an extractor can produce (rules may only refer to these).
FEATURE_NAMES = frozenset(
    {
        "target.sensitivity",
        "target.environment",
        "path.is_system",
        "path.is_secrets",
        "path.is_config",
        "path.is_ci_or_infra",
        "cmd.is_shell_string",
        "cmd.has_privilege",
        "cmd.recursive_delete",
        "cmd.has_force_flag",
        "cmd.pipe_to_shell",
        "cmd.obfuscation",
        "cmd.network_fetch",
        "cmd.package_install",
        "cmd.redirect_to_path",
        "cmd.system_control",
        "sql.is_ddl",
        "sql.drop_or_truncate",
        "sql.update_without_where",
        "sql.delete_without_where",
        "sql.write_in_db_query",
        "sql.grant_or_revoke",
        "sql.statement_count_gt_one",
        "http.is_mutating",
        "http.is_delete",
        "http.host_unregistered",
        "http.private_address",
        "http.sensitive_endpoint",
        "git.force",
        "git.protected_branch",
        "scope.recursive",
        "scope.estimated_items",
        "scope.estimated_rows",
        "scope.overwrites",
        "impact.irreversible",
        "agent.denial_rate_1h",
        "agent.rate_ratio_5m",
        "agent.age_hours",
        "agent.is_advisory",
    }
)


def extract(ctx: RiskContext) -> Features:
    """Run every extractor. An extractor error raises: the caller fails closed."""
    found: Features = {}
    for extractor in EXTRACTORS:
        found.update(extractor(ctx))
    found.update(extract_impact(ctx, found))
    return found
