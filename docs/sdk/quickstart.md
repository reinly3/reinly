# Quickstart: a governed agent in 10 minutes

This guide takes a Python agent from "calls tools directly" to "every tool call is checked by Reinly first". You need Python 3.11+ and a running Reinly (local: `make stack`, see `docs/development/`).

## 1. Install (1 minute)

```bash
pip install reinly                  # no dependencies
pip install "reinly[langchain]"     # only if you use LangChain
```

## 2. Register the agent and get its key (2 minutes)

An admin registers each agent once, in the dashboard or with the API. From Python, using an admin token:

```python
from reinly import register_agent

agent, api_key = register_agent(
    "http://localhost:8000", admin_token="<admin access token>",
    name="release-bot", roles=["developer"], enforcement_mode="gateway",
)
print(agent["agent_id"], api_key)   # the key is shown once: put it in your secret store
```

Give the agent its key through the environment:

```bash
export REINLY_BASE_URL=http://localhost:8000
export REINLY_API_KEY=rk_live_...
export REINLY_ENV=local            # only on your machine; allows http:// and dev options
```

## 3. Send your first governed action (2 minutes)

```python
from reinly import Reinly, actions, ActionRejected

reinly = Reinly.from_env()

try:
    status = reinly.run(actions.terminal(["pytest", "-q"]))
    print(status.status, status.result)
except ActionRejected as error:
    print("Reinly said no:", error.code, error)
```

What happens:
- `run()` proposes the action.
- Reinly checks policies and scores risk.
- If the action is LOW and allowed, the gateway runs it in the same request and you get the result back.
- MEDIUM and HIGH actions wait for a human. `run()` long-polls until someone decides, then executes the action.
- A blocked or rejected action raises a subclass of `ActionRejected`: `ActionBlocked`, `ApprovalRejected`, `ApprovalTimeout`, `AgentSuspended` or `KillSwitchActive`.

Build actions with the helpers in `reinly.actions`:

| Helpers | Covers |
|---|---|
| `file_read`, `file_write`, `file_modify`, `file_delete` | files |
| `terminal` | commands; prefer `argv` over a `shell` string |
| `db_query`, `db_write` | databases; use bind `params`, never string-format SQL |
| `api_call` | HTTP; pass `credential_ref`, never a secret |
| `git_commit`, `git_push` | git |
| `other` | anything else |

## 4. Govern your existing tools (3 minutes)

**Decorator.** Each call of the function becomes an action:

```python
@reinly.governed(lambda path: actions.file_delete("workspace", path, recursive=True),
                 mode="advisory")
def delete_dir(path: str) -> str:
    shutil.rmtree(WORKSPACE / path)       # runs only if Reinly authorised it
    return f"deleted {path}"
```

- `mode="advisory"`: your function runs locally after authorisation, and its outcome is reported back to Reinly.
- `mode="gateway"`: your function body never runs. Reinly's gateway executes the action, which holds the credentials, and you get the result back.

**Context manager.** For a block of code:

```python
with reinly.section(actions.db_write("app_db", "UPDATE users SET plan = $1 WHERE id = $2",
                                     params=["pro", 42])) as section:
    rows = my_db.execute(...)
    section.rows_affected = rows
```

**LangChain.** Wrap tools and keep their names and schemas:

```python
from reinly.adapters.langchain import govern_tool, UsageCallback

safe = govern_tool(reinly, run_tests_tool,
                   lambda path: actions.terminal(["pytest", "-q", path]), mode="gateway")
agent = create_react_agent(model, [safe])
agent.invoke(inputs, config={"callbacks": [UsageCallback(reinly)]})   # token usage
```

When an action is rejected, the model is told *"Blocked by governance … Do not retry this action."* and continues. If Reinly is unreachable, the run stops.

**Other frameworks and MCP.** CrewAI, AutoGen, the OpenAI Agents SDK, OpenAI function calling, Anthropic tool use and any MCP client (through `reinly-mcp-proxy`) work the same way. See [adapters.md](adapters.md).

## 5. Waiting for approvals (1 minute)

| Mode | Code |
|---|---|
| Blocking (default) | `reinly.authorize(action)` or `reinly.run(action)` |
| Async | `await AsyncReinly.from_env().run(action)`; `@aio_client.governed(...)` works on `async def` |
| Callback | `status = reinly.propose(action, wait_seconds=0)` then `reinly.wait_in_background(status, on_decision)` |

The local wait is capped by `approval_timeout_s` (default 1 h). The approval's own expiry, set by policy, usually ends it first.

## 6. Know what happens when things go wrong (1 minute)

| Situation | What the SDK does |
|---|---|
| Reinly unreachable / 5xx | Retries idempotent calls (at most 3, with backoff), then raises `GovernanceUnavailable`. **The tool does not run.** After repeated failures the circuit breaker fails fast for 30 s. |
| Agent suspended / global kill switch | Raises `AgentSuspended` / `KillSwitchActive`. With `reinly.watch_kill_switch()`, the agent also notices within 5 s and refuses locally, without calling the API. |
| Token expired | Refreshes once, transparently. |
| Token usage records | Buffered offline (`reinly.usage.record(...)`) and sent later. Proposals are **never** buffered. |

There is no fail-open setting. `on_unavailable="raise_only_in_dev"` (only with `REINLY_ENV=local`) skips retries so a missing local server fails immediately. It still never runs the tool.

## 7. Test your agent without a server

```python
from reinly.testing import MockReinlyServer

with MockReinlyServer(decide=lambda a: "deny" if a["type"] == "file_delete" else "allow") as server:
    client = Reinly(server.url, server.api_key, environment="test")
    ...
    server.approve(action_id); server.engage_global(); server.fail_next(3, 503)
```

`examples/plain_agent.py` runs offline with the mock server. Adapters for other frameworks can be checked with `reinly.adapters.conformance.check_adapter`.

## 8. Report what the agent spends (optional)

Reinly turns token counts into costs using the model prices an admin keeps on the dashboard's **Costs** page, then shows totals per agent and enforces per-agent budgets.

```python
# LangChain: one callback captures every LLM call (chat models and older LLM classes).
agent.invoke(inputs, config={"callbacks": [UsageCallback(reinly)]})
# Behind a proxy or self-hosted model, say who serves it:
UsageCallback(reinly, provider="azure")

# Any other framework: record it yourself after each LLM call.
reinly.usage.record("anthropic", "claude-haiku-4-5", input_tokens=1200, output_tokens=300,
                    action_id=decision.action_id)   # optional link to a governed action
reinly.usage.flush()   # also flushed in the background and on close()
```

- Records are buffered and sent in batches. A batch the server refuses as invalid (for example, an `action_id` that belongs to another agent) is dropped and counted in `reinly.usage.rejected` rather than retried forever.
- Calls to LLM APIs made **through the gateway** (`api_call` to `api.openai.com`, `api.anthropic.com`, …) are costed automatically from the response's `usage` block; don't record those twice.
- If the agent has a budget with auto-suspend, crossing the limit suspends it like an admin would: the next proposal raises `AgentSuspended`.
