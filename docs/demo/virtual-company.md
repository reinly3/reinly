# The virtual company (task 14.17)

Five AI agents work at the same time while Reinly governs them. You are the person who approves or rejects. Use it to show clients how Reinly works, or to test approvals by hand.

## What is real and what isn't

| Real | Pretend |
|---|---|
| Agent registration, keys and roles | The agents: they follow a script, no AI model is called |
| Policies, risk scores and decisions | The bank, e-mail, customer database and Git |
| Your approvals and rejections | The token counts and prices (provider `simulated`) |
| The gateway, for the coding agent's files and command | |
| The audit log, live activity and cost page | |

Say this to the audience: "The agents are scripted. Every decision you see is Reinly's."

## Run it

You need the local stack and the dashboard running, Python 3.11+, `pip install httpx`, a super admin, and a second user with the approver role for the high-risk request.

```powershell
python scripts/simulate_company.py
```

1. It asks for the super admin's e-mail and password (or reads `REINLY_ADMIN_EMAIL` and `REINLY_ADMIN_PASSWORD`).
2. Keep **Pending approvals** open in the dashboard and decide what the agents ask for.
3. For the refund, sign in as the approver in a private window. Whoever starts the simulation owns the agents, and an owner can't approve their own agent's flagged action.
4. Read the summary at the end, then open Live activity, Risk monitoring, Costs and the Audit log.

**Older Python on Windows?** Install a newer one next to it and name it when you run the script:

```powershell
winget install -e --id Python.Python.3.12
py -3.12 -m pip install httpx
py -3.12 scripts/simulate_company.py
```

| Option | Does |
|---|---|
| `--pace 8` | Seconds between steps (4). Slower is easier to present |
| `--patience 3` | Minutes an agent waits for an approval (10). After that it withdraws the request |
| `--cleanup` | Deactivates the virtual agents of earlier runs. Their history stays in the audit log |

## The story

| Agent | Runs by itself | Asks a person | Blocked |
|---|---|---|---|
| coding-agent | Writes and reads release notes | Runs the tests | Changes the secrets file |
| support-agent | Looks up an order | E-mails the customer | |
| finance-agent | Checks a payment | Sends an invoice; **refunds 4,900 USD (high risk)** | |
| data-agent | Counts customers | Corrects one customer | Deletes the whole database |
| release-agent | | Pushes a branch | Overwrites the main branch |

**The moment to show:** the order was 49 USD, and the agent asks to refund 4,900. The amount is in the exact payload. Reject it with a reason: the agent gets your reason and no money moves.

**Also worth showing:** click **Stop all agents** while requests are waiting. Every agent stops at its next step.

## Good to know

- With your own policies the results can differ. The summary lists every step that was decided differently.
- Every run registers new agents, because a busy agent's score rises. Use `--cleanup` between demos.
- The costs land in the same Costs page as real usage, under the provider `simulated`. Use a test installation, not one with real data.
- If the coding agent fails with "Permission denied", the workspace volume was created before the fix in this task. Run once: `docker run --rm -v reinly_workspace:/w alpine chown -R 10001:10001 /w`
