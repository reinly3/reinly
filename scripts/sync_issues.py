"""Create or update GitHub labels, milestones and issues from docs/development/tasks.yaml.

Idempotent: issues are matched by the "[<task id>]" prefix in their title, so running it
again updates labels and open/closed state instead of creating duplicates.

Requires the GitHub CLI (`gh`) logged in with write access to the repository.

Usage:
    python scripts/sync_issues.py --phases 1 2 --dry-run
    python scripts/sync_issues.py --phases 1 2
    python scripts/sync_issues.py --all
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

import yaml

REPO = "reinly3/reinly"
TASKS_FILE = Path(__file__).resolve().parent.parent / "docs" / "development" / "tasks.yaml"

STATUS_LABELS = {
    "todo": ("status: todo", "ededed"),
    "in_progress": ("status: in progress", "fbca04"),
    "review": ("status: in review", "0e8a16"),
    "done": ("status: done", "5319e7"),
    "blocked": ("status: blocked", "b60205"),
}
EXECUTOR_LABELS = {
    "ai": ("executor: ai", "1d76db", "AI agent can implement; always needs human PR review"),
    "human": ("executor: human", "d93f0b", "Needs people: meetings, sign-offs, decisions, tests"),
}


def gh(*args: str, payload: dict[str, Any] | None = None) -> Any:
    """Call `gh api` and return parsed JSON (or None for empty output)."""
    cmd = ["gh", "api", *args]
    if payload is not None:
        cmd += ["--input", "-"]
    result = subprocess.run(  # noqa: S603 - fixed executable, arguments built by this script
        cmd,
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout) if result.stdout.strip() else None


def paginate(path: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page = 1
    while True:
        sep = "&" if "?" in path else "?"
        batch = gh(f"{path}{sep}per_page=100&page={page}")
        if not batch:
            return items
        items.extend(batch)
        page += 1


def issue_body(task: dict[str, Any], phase: dict[str, Any]) -> str:
    deps = ", ".join(task["depends_on"]) or "none"
    est = f"{task['estimate_days']}d" if task["estimate_days"] is not None else "ongoing / research"
    pr = f"\n**PR:** #{task['pr']}" if task.get("pr") else ""
    return (
        f"**Schedule task {task['id']}** — "
        f"Phase {task['phase']}: {phase['name']} ({phase['weeks']})\n\n"
        f"**Estimate:** {est}  \n**Depends on:** {deps}  \n**Milestone:** {task['milestone']}  \n"
        f"**Executor:** {task['executor']}{pr}\n\n"
        "Source of truth for status: `docs/development/tasks.yaml`. "
        "Update the status there in the PR that does the work.\n\n"
        "<!-- managed by scripts/sync_issues.py -->"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--phases", type=int, nargs="+", help="phase numbers to sync")
    group.add_argument("--all", action="store_true", help="sync every task")
    parser.add_argument("--dry-run", action="store_true", help="print what would change")
    args = parser.parse_args()

    data = yaml.safe_load(TASKS_FILE.read_text(encoding="utf-8"))
    phases = {int(k): v for k, v in data["phases"].items()}
    tasks = [t for t in data["tasks"] if args.all or t["phase"] in args.phases]

    wanted_labels = {f"phase {n}": ("c5def5", p["name"]) for n, p in phases.items()}
    wanted_labels.update({name: (color, "") for name, color in STATUS_LABELS.values()})
    wanted_labels.update({name: (color, desc) for name, color, desc in EXECUTOR_LABELS.values()})

    existing_labels = {lbl["name"] for lbl in paginate(f"repos/{REPO}/labels")}
    for name, (color, desc) in wanted_labels.items():
        if name not in existing_labels:
            print(f"create label: {name}")
            if not args.dry_run:
                gh(
                    f"repos/{REPO}/labels",
                    payload={"name": name, "color": color, "description": desc},
                )

    milestones = {m["title"]: m["number"] for m in paginate(f"repos/{REPO}/milestones?state=all")}
    for key, desc in data["milestones"].items():
        title = f"{key}: {desc}"
        if title not in milestones:
            print(f"create milestone: {title}")
            if not args.dry_run:
                created = gh(f"repos/{REPO}/milestones", payload={"title": title})
                milestones[title] = created["number"]
    ms_number = {key: milestones.get(f"{key}: {desc}") for key, desc in data["milestones"].items()}

    issues = {}
    for issue in paginate(f"repos/{REPO}/issues?state=all"):
        if "pull_request" in issue or not issue["title"].startswith("["):
            continue
        issues[issue["title"].split("]", 1)[0][1:]] = issue

    for t in tasks:
        title = f"[{t['id']}] {t['title']}"
        labels = [
            f"phase {t['phase']}",
            STATUS_LABELS[t["status"]][0],
            EXECUTOR_LABELS[t["executor"]][0],
        ]
        state = "closed" if t["status"] == "done" else "open"
        payload = {
            "title": title,
            "body": issue_body(t, phases[t["phase"]]),
            "labels": labels,
            "milestone": ms_number[t["milestone"]],
        }
        if t["id"] not in issues:
            print(f"create issue: {title}")
            if not args.dry_run:
                gh(f"repos/{REPO}/issues", payload=payload)
                if state == "closed":
                    print("  (created as open; re-run to close)")
        else:
            current = issues[t["id"]]
            current_labels = sorted(lbl["name"] for lbl in current["labels"])
            if current_labels != sorted(labels) or current["state"] != state:
                print(f"update issue #{current['number']}: {title}")
                if not args.dry_run:
                    gh(
                        f"repos/{REPO}/issues/{current['number']}",
                        "-X",
                        "PATCH",
                        payload={**payload, "state": state},
                    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
