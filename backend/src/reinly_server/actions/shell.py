"""Shell command parsing shared by the risk engine and the policy engine (tasks 7.1.5, 18.4).

Agents choose the command text, so anything that inspects it must assume the text was
written to slip past a pattern: ``/bin/rm`` instead of ``rm``, a newline or backticks
instead of ``;``, quotes around ``/``, a wrapper such as ``env`` or ``sh -c``. This module
splits a command into simple commands the way a shell would (closely enough for review),
and produces a *normalised* form of each one for pattern matching:

* the program is reduced to its basename, after environment assignments, wrappers
  (``env``, ``nice``, ``xargs``, ...) and privilege tools (kept as a leading ``sudo``);
* quotes and backslash escapes are removed (``r''m`` is ``rm``);
* ``;``, ``&``, ``|``, newlines, backticks and ``$( )`` all separate commands;
* absolute paths are tidied (``//`` and ``/.`` are ``/``) and ``${HOME}`` is ``$HOME``;
* code passed to ``sh -c`` / ``bash -c`` (and the like) is split and normalised too.

The normalised form is an over-approximation for review. It is never executed, and the
policy engine uses it only to make deny and approval rules match *more*, never to allow.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from functools import lru_cache

SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish", "python", "python3", "node",
                    "perl", "ruby", "php", "pwsh", "powershell"})  # fmt: skip
POSIX_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
PRIVILEGE = frozenset({"sudo", "su", "doas", "pkexec", "runas"})
WRAPPERS = frozenset({"env", "nohup", "time", "command", "exec", "nice", "ionice", "stdbuf",
                      "timeout", "xargs", "watch"})  # fmt: skip
# Options of a wrapper that take a separate value ("nice -n 10 rm ..."), and wrappers
# whose first positional argument is not the command ("timeout 5 rm ...").
WRAPPER_VALUE_OPTIONS = {
    "nice": {"-n"},
    "ionice": {"-c", "-n", "-p"},
    "env": {"-u", "-C", "-S"},
    "xargs": {"-n", "-I", "-L", "-P", "-d", "-s", "-E", "-a"},
    "watch": {"-n", "-d"},
    "timeout": {"-s", "-k"},
    "stdbuf": {"-i", "-o", "-e"},
}
WRAPPER_POSITIONALS = {"timeout": 1}

# Characters that end a simple command. Redirections ("<", ">") stay inside the command.
_SEPARATORS = frozenset(";&|()`\n")
_PUNCTUATION = ";&|<>()`\n"
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
MAX_DEPTH = 2


def split_commands(text: str) -> tuple[list[list[str]], list[str], bool]:
    """Split a shell string into simple commands; also returns operators and parse success."""
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=_PUNCTUATION)
        lexer.whitespace = " \t\r"  # a newline separates commands, as in a shell
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:  # unbalanced quotes: fall back to splitting on separators
        words = re.split(r"[;&|()`\n]+", text)
        return [w.split() for w in words if w.split()], [], False
    commands: list[list[str]] = [[]]
    operators: list[str] = []
    for token in tokens:
        if set(token) <= _SEPARATORS:
            operators.append(token)
            commands.append([])
        else:
            commands[-1].append(token)
    return [c for c in commands if c], operators, True


def command_word(words: list[str]) -> tuple[str, list[str], bool]:
    """(program basename, its arguments, privileged?) skipping env vars and wrappers."""
    privileged = False
    i = 0
    while i < len(words):
        word = posixpath.basename(words[i])
        if _ASSIGNMENT.match(words[i]):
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
            takes_value = WRAPPER_VALUE_OPTIONS.get(word, set())
            while i < len(words) and words[i].startswith("-"):
                i += 2 if words[i] in takes_value else 1
            i += WRAPPER_POSITIONALS.get(word, 0)
            continue
        return word, words[i + 1 :], privileged
    return "", [], privileged


def _tidy(arg: str) -> str:
    arg = arg.replace("${HOME}", "$HOME")
    if arg.startswith("/"):
        trailing = arg.endswith("/") and len(arg) > 1
        arg = posixpath.normpath(re.sub("/+", "/", arg))
        if arg == "//":  # POSIX normpath keeps a leading "//"
            arg = "/"
        if trailing and arg != "/":
            arg += "/"
    return arg


@lru_cache(maxsize=2048)
def normalised_commands(text: str, depth: int = 0) -> tuple[str, ...]:
    """Each simple command in ``text`` in normalised form (see the module docstring)."""
    out: list[str] = []
    commands, _, _ = split_commands(text)
    for words in commands:
        program, args, privileged = command_word(words)
        if not program:
            continue
        line = " ".join([*(["sudo"] if privileged else []), program, *map(_tidy, args)])
        out.append(line)
        if program in POSIX_SHELLS and "-c" in args and depth < MAX_DEPTH:
            index = args.index("-c")
            if index + 1 < len(args):
                out.extend(normalised_commands(args[index + 1], depth + 1))
    return tuple(out)
