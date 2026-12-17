"""Print task progress per phase from docs/development/tasks.yaml.

Usage:
    python scripts/tasks_progress.py            # table per phase
    python scripts/tasks_progress.py --next 10  # next tasks whose dependencies are done
"""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

TASKS_FILE = Path(__file__).resolve().parent.parent / "docs" / "development" / "tasks.yaml"
STATUSES = ("todo", "in_progress", "review", "done", "blocked")


def load() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(TASKS_FILE.read_text(encoding="utf-8"))
    return data


def validate(data: dict[str, Any]) -> list[str]:
    """Return a list of problems in the task file (empty if valid)."""
    problems: list[str] = []
    ids = [t["id"] for t in data["tasks"]]
    seen: set[str] = set()
    for task_id in ids:
        if task_id in seen:
            problems.append(f"duplicate id {task_id}")
        seen.add(task_id)
    valid_deps = seen | set(data["milestones"])
    for t in data["tasks"]:
        if t["status"] not in STATUSES:
            problems.append(f"{t['id']}: bad status {t['status']!r}")
        if t["executor"] not in ("ai", "human"):
            problems.append(f"{t['id']}: bad executor {t['executor']!r}")
        problems.extend(
            f"{t['id']}: unknown dependency {dep!r}"
            for dep in t["depends_on"]
            if dep not in valid_deps
        )
    return problems


def next_tasks(data: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    """Tasks that are todo and whose dependencies are all done.

    A milestone dependency (e.g. "M0") counts as done when every task in it is done.
    """
    done = {t["id"] for t in data["tasks"] if t["status"] == "done"}
    for key in data["milestones"]:
        if all(t["status"] == "done" for t in data["tasks"] if t["milestone"] == key):
            done.add(key)
    ready = [
        t
        for t in data["tasks"]
        if t["status"] == "todo" and all(dep in done for dep in t["depends_on"])
    ]
    return ready[:limit]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--next", type=int, metavar="N", help="list the next N ready tasks")
    args = parser.parse_args()

    data = load()
    problems = validate(data)
    if problems:
        print("tasks.yaml has problems:")
        for p in problems:
            print("  -", p)
        return 1

    if args.next:
        for t in next_tasks(data, args.next):
            print(f"{t['id']:>8}  [{t['executor']:5}]  {t['title']}")
        return 0

    print(f"{'Phase':<46} {'done':>5} {'review':>7} {'total':>6}")
    total: Counter[str] = Counter()
    for num, phase in data["phases"].items():
        tasks = [t for t in data["tasks"] if t["phase"] == int(num)]
        c = Counter(t["status"] for t in tasks)
        total.update(c)
        print(f"{num:>2} {phase['name']:<43} {c['done']:>5} {c['review']:>7} {len(tasks):>6}")
    print(f"{'All':<46} {total['done']:>5} {total['review']:>7} {len(data['tasks']):>6}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
