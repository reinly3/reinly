"""A strict unified-diff applier for ``file_modify`` (no fuzz, no offsets).

Every context and removed line must match the current file exactly, in order, or the
patch is refused. That way the change that runs is exactly the one that was approved.
"""

from __future__ import annotations

import re

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class PatchError(ValueError):
    pass


def apply_patch(original: str, patch: str) -> str:
    source = original.splitlines(keepends=True)
    lines = patch.splitlines(keepends=True)
    out: list[str] = []
    position = 0  # index into source
    i = 0
    saw_hunk = False
    while i < len(lines):
        line = lines[i]
        if line.startswith(("--- ", "+++ ", "diff ", "index ")) and not saw_hunk:
            i += 1
            continue
        match = HUNK.match(line)
        if not match:
            if line.strip() == "" and not saw_hunk:
                i += 1
                continue
            raise PatchError(f"unexpected line {i + 1}: {line[:40]!r}")
        saw_hunk = True
        start = int(match.group(1))
        old_len = int(match.group(2) or "1")
        target = max(0, start - 1) if old_len else start
        if target < position or target > len(source):
            raise PatchError("hunks overlap or point outside the file")
        out.extend(source[position:target])
        position = target
        i += 1
        removed = added = 0
        while i < len(lines) and not lines[i].startswith("@@"):
            body = lines[i]
            if body.startswith("\\"):  # "\ No newline at end of file"
                if out and out[-1].endswith("\n"):
                    out[-1] = out[-1][:-1]
                i += 1
                continue
            tag, text = body[:1], body[1:]
            if tag in (" ", "-"):
                if position >= len(source) or source[position].rstrip("\r\n") != text.rstrip(
                    "\r\n"
                ):
                    raise PatchError(f"context does not match at line {position + 1}")
                if tag == " ":
                    out.append(source[position])
                else:
                    removed += 1
                position += 1
            elif tag == "+":
                out.append(text if text.endswith("\n") else text + "\n")
                added += 1
            else:
                raise PatchError(f"bad hunk line: {body[:40]!r}")
            i += 1
        if removed > old_len:
            raise PatchError("hunk removes more lines than it declares")
        del added
    if not saw_hunk:
        raise PatchError("the patch has no hunks")
    out.extend(source[position:])
    return "".join(out)
