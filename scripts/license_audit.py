#!/usr/bin/env python3
"""License audit of runtime dependencies (task 18.16).

Walks the runtime dependency closure of a Python distribution installed in the current
environment (``--python reinly-server``), or of an npm package's production dependencies
(``--npm dashboard``), reads each dependency's declared license, and classifies it:

* **allowed**: permissive licenses (MIT, BSD, Apache-2.0, ISC, PSF, ...), plus MPL-2.0,
  whose copyleft is per file and doesn't reach our code;
* **review**: weak copyleft (LGPL) or anything not recognised. Listed, fails with
  ``--strict``;
* **denied**: strong copyleft or source-available licenses (GPL, AGPL, SSPL, BUSL, ...).
  Always fails.

Exceptions reviewed by a person go in ``scripts/license_exceptions.json`` as
``{"name": "reason"}``. Prints a Markdown table; exit code 1 on a denied license.

    python scripts/license_audit.py --python reinly-server --python reinly
    python scripts/license_audit.py --npm dashboard --npm sdk-typescript
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCEPTIONS = Path(__file__).with_name("license_exceptions.json")

ALLOWED = re.compile(
    r"\b(MIT|BSD|Apache|ISC|PSF|Python Software Foundation|Python-2\.0|0BSD|Unlicense|"
    r"CC0|BlueOak|Zlib|MPL|Mozilla Public License|HPND|Historical Permission)",
    re.IGNORECASE,
)
REVIEW = re.compile(r"\b(LGPL|Lesser General Public|EPL|Eclipse)", re.IGNORECASE)
DENIED = re.compile(
    r"\b(AGPL|Affero|(?<!L)GPL|GNU General Public|SSPL|Server Side Public|BUSL|Business Source|"
    r"Commons Clause|Elastic License)",
    re.IGNORECASE,
)


def classify(license_text: str) -> str:
    if not license_text or license_text.upper() in ("UNKNOWN", "NONE"):
        return "review"
    if DENIED.search(license_text) and not re.search(r"linking exception", license_text, re.I):
        return "denied"
    if REVIEW.search(license_text):
        return "review"
    if ALLOWED.search(license_text):
        return "allowed"
    return "review"


def _python_license(dist: metadata.Distribution) -> str:
    meta = dist.metadata
    expression = meta.get("License-Expression")
    if expression:
        return str(expression)
    classifiers = [
        c.split("::")[-1].strip()
        for c in meta.get_all("Classifier") or []
        if c.startswith("License ::") and c.split("::")[-1].strip() != "OSI Approved"
    ]
    if classifiers:
        return " / ".join(classifiers)
    text = str(meta.get("License") or "").strip()
    return text.splitlines()[0][:80] if text else "UNKNOWN"


def python_closure(root: str) -> dict[str, tuple[str, str]]:
    from packaging.requirements import Requirement  # only needed for Python packages

    found: dict[str, tuple[str, str]] = {}
    queue = [(root, frozenset[str]())]
    while queue:
        name, extras = queue.pop()
        key = name.lower().replace("_", "-")
        if key in found:
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            found[key] = ("(not installed)", "NOT INSTALLED")
            continue
        found[key] = (dist.version, _python_license(dist))
        for raw in dist.requires or []:
            requirement = Requirement(raw)
            marker = requirement.marker
            if marker is not None and not any(
                marker.evaluate({"extra": extra}) for extra in (extras or {""})
            ):
                continue
            queue.append((requirement.name, frozenset(requirement.extras)))
    found.pop(root.lower().replace("_", "-"), None)
    return found


def npm_closure(directory: str) -> dict[str, tuple[str, str]]:
    npm = shutil.which("npm")
    if npm is None:
        raise SystemExit("npm not found")
    result = subprocess.run(  # noqa: S603
        [npm, "ls", "--omit=dev", "--all", "--json", "--long"],
        cwd=ROOT / directory, capture_output=True, text=True, check=False,
    )  # fmt: skip
    tree = json.loads(result.stdout or "{}")
    found: dict[str, tuple[str, str]] = {}

    def walk(deps: dict[str, dict[str, object]]) -> None:
        for name, info in (deps or {}).items():
            if name in found:
                continue
            license_value = info.get("license") or "UNKNOWN"
            if isinstance(license_value, dict):
                license_value = license_value.get("type", "UNKNOWN")
            found[name] = (str(info.get("version", "?")), str(license_value))
            walk(info.get("dependencies") or {})  # type: ignore[arg-type]

    walk(tree.get("dependencies") or {})
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--python", action="append", default=[], help="installed distribution")
    parser.add_argument("--npm", action="append", default=[], help="directory with node_modules")
    parser.add_argument("--strict", action="store_true", help="also fail on 'review'")
    args = parser.parse_args()
    exceptions: dict[str, str] = json.loads(EXCEPTIONS.read_text()) if EXCEPTIONS.exists() else {}
    failed = False
    for kind, roots in (("python", args.python), ("npm", args.npm)):
        for root in roots:
            deps = python_closure(root) if kind == "python" else npm_closure(root)
            counts = {"allowed": 0, "review": 0, "denied": 0}
            rows = []
            for name, (version, license_text) in sorted(deps.items()):
                verdict = classify(license_text)
                if name in exceptions and verdict != "allowed":
                    verdict = "allowed (exception)"
                counts[verdict.split()[0]] += 1
                if verdict != "allowed":
                    rows.append(f"| {name} | {version} | {license_text} | {verdict} |")
                if verdict == "denied" or (args.strict and verdict == "review"):
                    failed = True
            print(f"\n### {kind}: {root} ({len(deps)} runtime dependencies)\n")
            print(f"allowed {counts['allowed']}, review {counts['review']}, "
                  f"denied {counts['denied']}\n")  # fmt: skip
            if rows:
                print("| Package | Version | License | Verdict |\n|---|---|---|---|")
                print("\n".join(rows))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
