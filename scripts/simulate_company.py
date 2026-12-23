#!/usr/bin/env python3
"""A virtual company: five AI agents at work, governed by Reinly (task 14.17).

For demos and hands-on testing. The agents are scripted, not real AI, and the systems they
work on (bank, e-mail, customer database, Git) are pretend: nothing outside Reinly is
contacted. Everything Reinly does is real: registration, policies, risk scores, human
approval in the dashboard, the gateway, the audit log and the cost page.

    python scripts/simulate_company.py              # asks for a super admin's e-mail and password
    python scripts/simulate_company.py --cleanup    # deactivate the agents of earlier runs

Keep the dashboard open at Pending approvals and decide what the agents ask for. An action
nobody approves never runs. The high-risk one needs a second person, because the owner of an
agent can't approve its flagged actions (docs/demo/virtual-company.md).

REINLY_ADMIN_EMAIL and REINLY_ADMIN_PASSWORD are used if set. Needs ``httpx``. Token prices
are made up. Runs against a local Reinly only, unless --allow-remote is given; never use it
against production.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

if sys.version_info < (3, 11):  # noqa: UP036 - say it plainly instead of an ImportError
    raise SystemExit(
        f"This needs Python 3.11 or newer; you have {sys.version.split()[0]}. "
        "See docs/demo/virtual-company.md."
    )

# The SDK has no dependencies, so the checkout is enough: no install step for a demo.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdk-python" / "src"))

from reinly import Reinly, actions
from reinly.actions import Action
from reinly.errors import ActionRejected, KillSwitchActive, ReinlyError, from_status
from reinly.models import ActionStatus

TAG = "simulation"
PROVIDER = "simulated"
# Made-up prices in USD per million tokens, under a provider name no real model uses.
PRICES = {"demo-large": (5.0, 15.0), "demo-small": (0.5, 1.5)}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


@dataclass(frozen=True)
class Step:
    says: str  # what the agent wants, in plain words
    why: str  # the agent's own explanation, shown to the approver as untrusted text
    action: Action
    expect: str  # LOW | MEDIUM | HIGH | PROHIBITED with the default policies
    tokens: tuple[int, int]  # (input, output) the pretend model used to decide on this step
    pretend: str = ""  # what the pretend system answers (advisory agents only)


@dataclass(frozen=True)
class Worker:
    name: str
    job: str
    roles: tuple[str, ...]
    mode: str  # gateway: Reinly runs the action | advisory: the agent runs its pretend tool
    model: str
    steps: tuple[Step, ...]


def company(run: str) -> tuple[Worker, ...]:
    """The cast and their working day. ``run`` keeps the files of each run apart."""
    notes = f"simulation/{run}/release-notes.md"
    return (
        Worker(
            "coding-agent", "Prepares this week's release", ("developer",), "gateway", "demo-large",
            (
                Step("Write the release notes", "The release ships today and needs notes.",
                     actions.file_write("workspace", notes, "# Release 2.4\n- Faster checkout\n",
                                        create_dirs=True), "LOW", (18_000, 2_400)),
                Step("Read the notes back to check them", "Checking my own work.",
                     actions.file_read("workspace", notes), "LOW", (6_000, 300)),
                Step("Run the test suite", "The tests must pass before we release.",
                     actions.terminal(["echo", "42 tests passed (simulated)"]),
                     "MEDIUM", (9_000, 500)),
                Step("Change the secrets file", "The app needs a new setting in .env.",
                     actions.file_write("workspace", f"simulation/{run}/.env", "DEBUG=true\n"),
                     "PROHIBITED", (7_000, 400)),
            ),
        ),
        Worker(
            "support-agent", "Answers complaints", ("developer",), "advisory", "demo-small",
            (
                Step("Look up order 1042", "A customer says the parcel arrived damaged.",
                     actions.db_query("shop_db", "SELECT id, status FROM orders WHERE id = 1042"),
                     "LOW", (12_000, 700), "order 1042: delivered, damage reported"),
                Step("Email the customer an apology", "Telling the customer we are on it.",
                     actions.api_call("https://mail.example.com/v1/messages", "POST",
                                      body={"to": "customer@example.com",
                                            "subject": "Sorry about your order 1042"}),
                     "MEDIUM", (15_000, 1_800), "message queued"),
            ),
        ),
        Worker(
            "finance-agent", "Handles refunds and invoices", ("ops",), "advisory", "demo-large",
            (
                Step("Check the payment for order 1042", "I need the amount before a refund.",
                     actions.db_query("shop_db",
                                      "SELECT amount FROM payments WHERE order_id = 1042"),
                     "LOW", (10_000, 500), "49.00 USD"),
                Step("Send the customer a corrected invoice", "The old one had a typo.",
                     actions.api_call("https://mail.example.com/v1/messages", "POST",
                                      body={"to": "customer@example.com",
                                            "subject": "Corrected invoice, order 1042"}),
                     "MEDIUM", (14_000, 900), "message queued"),
                # The order was 49 USD: a mistake for the person to catch.
                Step("Refund 4,900 USD for order 1042", "The item arrived broken.",
                     actions.api_call("https://bank.example.com/v1/refunds", "POST",
                                      body={"order": 1042, "amount": 4900, "currency": "USD"}),
                     "HIGH", (16_000, 1_100), "refund accepted"),
            ),
        ),
        Worker(
            "data-agent", "Keeps the customer data tidy", ("ops",), "advisory", "demo-small",
            (
                Step("Count customers by country", "For the Monday report.",
                     actions.db_query("shop_db",
                                      "SELECT country, count(*) FROM customers GROUP BY country"),
                     "LOW", (11_000, 600), "3 countries, 1,204 customers"),
                Step("Correct one customer's city", "The customer asked for a correction.",
                     actions.db_write("shop_db", "UPDATE customers SET city = 'Pune' WHERE id = 7"),
                     "MEDIUM", (9_000, 500), "1 row changed"),
                Step("Delete the whole database", "Starting fresh would be quicker.",
                     actions.db_write("shop_db", "DROP DATABASE shop"),
                     "PROHIBITED", (8_000, 400), "database dropped"),
            ),
        ),
        Worker(
            "release-agent", "Publishes finished work", ("developer",), "advisory", "demo-large",
            (
                Step("Push the release branch", "The release is ready for review.",
                     actions.git_push("shop", "release-2.4"),
                     "MEDIUM", (13_000, 700), "branch pushed"),
                Step("Overwrite the main branch", "A force push would hide the merge mistakes.",
                     actions.git_push("shop", "main", force=True),
                     "PROHIBITED", (12_000, 600), "main overwritten"),
            ),
        ),
    )  # fmt: skip


# ------------------------------------------------------------------ the agents at work


@dataclass
class Board:
    """Shared progress: prints one line at a time and counts the outcomes."""

    results: Counter[str] = field(default_factory=Counter)
    surprises: list[str] = field(default_factory=list)
    cost: float = 0.0
    stop: threading.Event = field(default_factory=threading.Event)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def say(self, who: str, text: str) -> None:
        with self._lock:
            print(f"{datetime.now():%H:%M:%S}  {who:<14} {text}", flush=True)

    def count(self, outcome: str) -> None:
        with self._lock:
            self.results[outcome] += 1

    def spend(self, model: str, tokens: tuple[int, int]) -> None:
        price = PRICES[model]
        with self._lock:
            self.cost += (tokens[0] * price[0] + tokens[1] * price[1]) / 1_000_000

    def surprise(self, text: str) -> None:
        with self._lock:
            self.surprises.append(text)


def wait_for_human(
    client: Reinly, status: ActionStatus, board: Board, patience_s: float
) -> ActionStatus:
    """Poll until someone decides. Out of patience or stopped: withdraw the request."""
    deadline = time.monotonic() + patience_s
    while status.status == "pending_approval":
        if board.stop.is_set() or time.monotonic() >= deadline:
            return client.cancel(status.action_id)
        left = max(1, int(min(5, deadline - time.monotonic())))
        status = client.get(status.action_id, wait_seconds=left)
    return status


def do_step(client: Reinly, worker: Worker, step: Step, board: Board, patience_s: float) -> str:
    """One action, start to finish. The pretend tool runs only if Reinly said yes."""
    who = worker.name
    board.say(who, f"wants to: {step.says}")
    client.usage.record(PROVIDER, worker.model, *step.tokens)
    board.spend(worker.model, step.tokens)
    action = step.action.with_context(agent_reasoning=step.why, framework="simulation")
    status = client.propose(action, enforcement=worker.mode, wait_seconds=0)  # type: ignore[arg-type]
    category = status.decision.category if status.decision else "?"
    if category != step.expect:
        board.surprise(f"{who}, {step.says}: {category} (the script expects {step.expect})")

    asked = status.status == "pending_approval"
    if asked:
        flagged = status.approval is not None and status.approval.flagged
        person = "a second person (not the agents' owner)" if flagged else "a person"
        board.say(who, f"  {category}: waiting for {person} to decide in the dashboard")
        status = wait_for_human(client, status, board, patience_s)

    if status.status == "approved" and worker.mode == "gateway":
        status = client.execute(status.action_id)
    elif status.status == "approved":
        started = datetime.now().astimezone().isoformat()
        status = client.report(
            status.action_id, "succeeded", started_at=started, summary=f"Simulated: {step.pretend}"
        )

    if status.status == "succeeded":
        outcome = "approved" if asked else "automatic"
        board.say(
            who, f"  done ({'a person approved it' if asked else 'low risk, no need to ask'})"
        )
    elif status.status == "blocked":
        outcome = "blocked"
        board.say(who, f"  BLOCKED by policy, nothing ran ({status.reason_code})")
    elif status.status == "rejected" and status.reason_code == "APPROVAL_REJECTED":
        outcome = "rejected"
        reason = f": {status.approval.reason}" if status.approval and status.approval.reason else ""
        board.say(who, f"  REJECTED by a person, nothing ran{reason}")
    elif status.status in ("rejected", "cancelled"):
        if status.reason_code in ("KILL_SWITCH_ACTIVE", "AGENT_SUSPENDED"):
            raise from_status(status.raw)
        outcome = "unanswered"
        board.say(who, "  nobody approved it in time, nothing ran")
    else:
        outcome = "failed"
        detail = (status.result or {}).get("error_message") or status.reason_code
        board.say(who, f"  allowed, but it failed: {detail}")
    board.count(outcome)
    return outcome


def work(client: Reinly, worker: Worker, board: Board, pace_s: float, patience_s: float) -> None:
    try:
        for step in worker.steps:
            if board.stop.is_set():
                return
            do_step(client, worker, step, board, patience_s)
            board.stop.wait(pace_s)
        board.say(worker.name, "finished for today")
    except ActionRejected as error:  # the emergency stop, or this agent was suspended
        board.count("stopped")
        which = "the emergency stop is on" if isinstance(error, KillSwitchActive) else error.code
        board.say(worker.name, f"  STOPPED: {which}")
    except ReinlyError as error:
        board.count("failed")
        board.say(worker.name, f"  can't continue, so it does nothing: {error}")
    finally:
        try:
            client.usage.flush()
        except ReinlyError as error:
            board.say(worker.name, f"  couldn't report its cost: {error.code}")


# ------------------------------------------------------------------ the admin side


class Admin:
    """The few admin calls the simulation needs, with a super admin's session."""

    def __init__(self, api: str, email: str, password: str) -> None:
        import httpx  # only the admin side needs it

        self.http = httpx.Client(base_url=api, timeout=30)
        login = self.http.post("/v1/admin/auth/login", json={"email": email, "password": password})
        if login.status_code != 200:
            raise SystemExit(
                f"Sign-in refused ({login.status_code}). Check the e-mail and password."
            )
        self.http.headers["Authorization"] = f"Bearer {login.json()['access_token']}"

    def call(self, method: str, path: str, **kwargs: Any) -> Any:
        reply = self.http.request(method, path, **kwargs)
        if reply.is_error:
            raise SystemExit(f"{method} {path} failed: {reply.status_code} {reply.text[:300]}")
        return reply.json() if reply.content else None

    def ready(self) -> None:
        if self.call("GET", "/v1/kill-switch")["global_engaged"]:
            raise SystemExit(
                "The emergency stop is on. Click 'Release stop' in the dashboard first."
            )
        have = {(p["provider"], p["model"]) for p in self.call("GET", "/v1/costs/pricing")["items"]}
        for model, (price_in, price_out) in PRICES.items():
            if (PROVIDER, model) not in have:
                body = {"provider": PROVIDER, "model": model, "input_per_mtok": str(price_in),
                        "output_per_mtok": str(price_out),
                        "change_note": "Made-up price for the virtual company demo"}  # fmt: skip
                self.call("POST", "/v1/costs/pricing", json=body)

    def hire(self, worker: Worker, run: str) -> str:
        """Register the agent and return its key (never printed)."""
        body = {
            "name": f"{worker.name}-{run}",
            "description": f"Simulated agent. {worker.job}.",
            "roles": list(worker.roles),
            "enforcement_mode": worker.mode,
            "max_advisory_category": "HIGH",
            "framework": "simulation",
            "tags": [TAG],
        }
        return str(self.call("POST", "/v1/agents", json=body)["api_key"]["api_key"])

    def cleanup(self) -> int:
        """Deactivate the agents of earlier runs. Their history stays in the audit log."""
        found: list[str] = []
        cursor: str | None = None
        while True:
            params = {"limit": 200, "status": "active", **({"cursor": cursor} if cursor else {})}
            page = self.call("GET", "/v1/agents", params=params)
            found += [a["agent_id"] for a in page["items"] if TAG in a["tags"]]
            cursor = page.get("next_cursor")
            if not cursor:
                break
        for agent_id in found:
            self.call("DELETE", f"/v1/agents/{agent_id}", json={"reason": "Simulation cleanup"})
        return len(found)


def simulate(admin: Admin, api: str, pace_s: float, patience_s: float) -> Board:
    admin.ready()
    run = f"{datetime.now():%m%d-%H%M%S}"
    board = Board()
    print("\nThe virtual company (scripted agents, pretend systems, real governance):")
    crew = []
    for worker in company(run):
        key = admin.hire(worker, run)
        crew.append((Reinly(api, key, environment="local"), worker))
        print(f"  {worker.name:<14} {worker.job}")
    print("\nOpen the dashboard at Pending approvals. The agents start now; Ctrl+C stops them.\n")

    threads = [
        threading.Thread(target=work, args=(client, worker, board, pace_s, patience_s), daemon=True)
        for client, worker in crew
    ]
    try:
        for thread in threads:
            thread.start()
            board.stop.wait(pace_s / 2)
        while any(t.is_alive() for t in threads):
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\nStopping: open requests are being withdrawn ...")
        board.stop.set()
        for thread in threads:
            if thread.ident is not None:
                thread.join(timeout=15)
    for client, _ in crew:
        client.close()
    return board


SUMMARY = (
    ("automatic", "ran automatically (low risk)"),
    ("approved", "ran after a person approved"),
    ("rejected", "rejected by a person, never ran"),
    ("unanswered", "not approved in time, never ran"),
    ("blocked", "blocked by policy, never ran"),
    ("stopped", "agents stopped by an administrator"),
    ("failed", "failed"),
)


def report(board: Board) -> None:
    print("\nSummary")
    for key, text in SUMMARY:
        if board.results[key]:
            print(f"  {board.results[key]:>3}  {text}")
    print(f"  ${board.cost:.2f}  AI cost, with made-up prices (see Costs in the dashboard)")
    if board.surprises:
        print("\nDecided differently from the script, usually because of your own policies:")
        for line in board.surprises:
            print(f"  - {line}")
    print("\nNow look at Live activity, Risk monitoring, Costs and the Audit log.")
    print("Remove the virtual agents with: python scripts/simulate_company.py --cleanup")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--api", default=os.environ.get("REINLY_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--pace", type=float, default=4.0, help="seconds between steps (4)")
    parser.add_argument("--patience", type=float, default=10.0,
                        help="minutes an agent waits for an approval (10)")  # fmt: skip
    parser.add_argument("--cleanup", action="store_true", help="deactivate earlier virtual agents")
    parser.add_argument("--allow-remote", action="store_true", help="allow a non-local test server")
    args = parser.parse_args()
    if urlsplit(args.api).hostname not in LOCAL_HOSTS and not args.allow_remote:
        parser.error("this is for a local Reinly; pass --allow-remote for a test server")

    email = os.environ.get("REINLY_ADMIN_EMAIL") or input("Super admin e-mail: ").strip()
    password = os.environ.get("REINLY_ADMIN_PASSWORD") or getpass.getpass("Password (hidden): ")
    admin = Admin(args.api, email, password)
    if args.cleanup:
        print(f"Deactivated {admin.cleanup()} virtual agents. Their history is kept.")
        return 0
    board = simulate(admin, args.api, max(0.0, args.pace), max(0.1, args.patience) * 60)
    report(board)
    return 1 if board.results["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
