# MVP demo script (task 14.7)

A 15-minute walkthrough of the MVP for the internal demo (14.8) and pilot users (14.13). It shows the core promise: **every agent action is checked before it runs, risky ones wait for a person, prohibited ones never run, and one click stops everything.**

## Before the demo (10 minutes)

1. Start a fresh local stack (see `docs/development/ONBOARDING.md`), or use staging once it exists. **Never use real data.**
2. Have two dashboard users: the seeded super admin and an approver.
   ```bash
   docker compose run --rm seed python -m reinly_server.auth.cli create-user \
     --email approver@example.com --role approver --name "Demo Approver"
   ```
   The password is printed once. Keep it in your password manager, not in the slides.
3. Seed the demo data with the super admin's credentials in your shell:
   ```bash
   REINLY_DEMO_ADMIN_EMAIL=... REINLY_DEMO_ADMIN_PASSWORD=... python scripts/demo_seed.py
   ```
   You should see three LOW actions allowed, four waiting for approval (one flagged HIGH), three blocked, and `ops-bot` suspended.
4. Open the dashboard twice: the super admin in a normal window, the approver in a private window.

## The demo

| Time | Show | Say |
|---|---|---|
| 0:00 | **Overview** (super admin) | "Four agents, ten actions today. Each one went through the same path: logged, kill switch, policy, risk, decision, a human if needed, then execution. The dots show where each action went and where it stopped." |
| 2:00 | **Live activity**: click the `curl … \| sudo sh` row | "The agent asked to pipe a remote script into a root shell. The baseline policy prohibits that, so it was blocked before anything ran. Here's the exact payload, why it scored 95, and the agent's own explanation, clearly marked as untrusted." |
| 4:00 | Click the `.env` write | "Risk score 70, but the policy deny wins regardless. A prohibited action can never be allowed just because its score is low." |
| 5:00 | **Pending approvals** (approver window) | "Four things are waiting for a person. Reinly says in plain words what each one will do, worked out from the exact payload, never from what the agent says about it. The payload and its hash are one click away." |
| 6:00 | Open `pytest -q` and approve it with a reason | "A reason is mandatory and goes into the audit log. This approval covers exactly this payload. If the agent changes one character, it needs a new approval." |
| 7:30 | Open `DELETE FROM sessions` (flagged) | "This is high risk: a delete with no WHERE clause. To approve it, I have to type the first 8 characters of the hash, which forces me to actually look." Reject it: "Not without a WHERE clause." |
| 9:00 | **Agents** → `ops-bot` | "This one was suspended earlier for repeated deletes. Its children are suspended with it. Here are its keys, roles and history." |
| 10:00 | **Policies** → open a policy → **Test an action** | "Before changing a rule you can test an action against your draft, without running anything." Show a file_delete under `billing/` needing approval in the draft. |
| 12:00 | **Stop all agents** (super admin) | "One control, on every page. It needs a reason and the exact phrase." Engage it. "Every agent is refused within seconds, and pending approvals are cancelled." (Optional: run `scripts/demo_seed.py --prefix demo2-` now; every proposal fails with `KILL_SWITCH_ACTIVE`.) Release it. |
| 13:30 | **Audit log** → Export | "Everything you just saw is in a hash-chained, append-only log, which you can export as CSV for an auditor." |
| 14:30 | Wrap up | "Governance, not just observability: we decide what agents may do, not only watch what they did." |

## Questions to expect

- **"What if Reinly is down?"** It fails closed. The SDK refuses to run the tool, and the server denies on any database, Redis, policy or gateway failure (`docs/testing/mvp-test-report.md` §3).
- **"Can an agent skip Reinly?"** In gateway mode, it doesn't hold the credentials: only the gateway can run the action, and only with a single-use token tied to the decision. Advisory mode is labelled as not tamper-proof.
- **"How fast is it?"** About 12 ms decision time and about 40 ms round trip at light load on a laptop-class machine. Throughput tuning is open (D3 in the test report).
- **"Which frameworks?"** Any Python agent via the SDK; LangChain has an adapter today. More adapters come in Phase 17.

## Showing several agents at work

`scripts/simulate_company.py` runs five virtual agents at the same time and waits for you to approve what they ask. See [virtual-company.md](virtual-company.md).

## After the demo

Run `docker compose down -v` to throw the demo data away, or keep it for the next session.
