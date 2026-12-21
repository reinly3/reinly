# Framework adapters and MCP proxy

Reinly governs tools, not frameworks. Each adapter wraps your existing tools so that every call goes to Reinly first, and it keeps their names, descriptions and argument schemas, so the model sees the same tools as before. The framework packages are optional extras.

| Framework | Install | Wrap | Refusal reaches the model as | When Reinly is unavailable |
|---|---|---|---|---|
| Plain Python | `reinly` | `@reinly.governed(...)`, `reinly.section(...)` | `ActionRejected` (your code decides) | `GovernanceUnavailable` is raised |
| LangChain | `reinly[langchain]` | `adapters.langchain.govern_tool` | `ToolException` text | the SDK error is re-raised and the run stops |
| CrewAI | `reinly[crewai]` | `adapters.crewai.govern_tool` | the tool's output | `GovernanceHalt` ends `crew.kickoff()` |
| AutoGen (0.4+) | `reinly[autogen]` | `adapters.autogen.govern_tool` | a tool error (`is_error`) | a tool error saying stop (see below) |
| OpenAI Agents SDK | `reinly[openai-agents]` | `adapters.openai.govern_function_tool` | the tool's output | `Runner.run` fails with the SDK error |
| OpenAI function calling | `reinly` | `adapters.openai.FunctionCallDispatcher` | the tool message's content | the SDK error propagates from the dispatcher |
| Anthropic tool use | `reinly` | `adapters.anthropic.ToolUseDispatcher` | a `tool_result` with `is_error` | the SDK error propagates from the dispatcher |
| Anthropic tool runner | `reinly[anthropic]` | `adapters.anthropic.govern_beta_tool` | `ToolError` (`is_error` result) | `GovernanceHalt` ends the runner |
| Any MCP client | `reinly[mcp]` | `reinly-mcp-proxy` in front of the MCP server | an `isError` result | an `isError` result saying stop |

Every adapter passes the conformance suite (`reinly.adapters.conformance`). In each case a refused call never runs, and neither does a call Reinly couldn't decide.

## The two outcomes that matter

**Refused** (blocked by policy, rejected by a reviewer, approval timed out, agent suspended, kill switch). The tool doesn't run. The model gets a short message such as *"Blocked by governance policy 'deny-prod-writes' (POLICY_DENIED). Do not retry this action."* and can carry on with something else.

**Reinly unavailable** (outage, bad credentials, invalid action). The tool doesn't run, and the agent must **stop**. If the model were told "the tool failed" instead, it could look for another way to do the same thing.

Several frameworks catch every `Exception` raised by a tool and hand it to the model. In CrewAI, the Anthropic tool runner and similar frameworks, an outage is therefore raised as `reinly.adapters.GovernanceHalt`. This is a `BaseException`, so those handlers don't catch it. Catch it at the top of your program if you want to log it and exit cleanly. `halt.error` is the SDK error.

**AutoGen is the exception.** In AutoGen 0.4–0.7, any exception that escapes a tool, even a `BaseException`, leaves `AssistantAgent` waiting forever. So the AutoGen adapter returns a tool error starting with `[reinly:halt]` and telling the model to stop. Use `halt_termination()` to end a team, or `was_halted(result)` after a single agent's `run()`. Nothing runs ungoverned in the meantime: every other governed call also fails closed.

## Mapping a tool call to an action

Every wrapper takes a `build` function. It receives the tool's arguments as keyword arguments and returns the `Action` the call stands for. That action is what policies and risk rules see:

```python
govern_tool(reinly, delete_tool, lambda path: actions.file_delete("workspace", path))
govern_tool(reinly, sql_tool, lambda query: actions.db_query("analytics", query))
govern_tool(reinly, http_tool, lambda url, method="GET": actions.api_call(url, method))
```

Use `mode="gateway"` for actions the gateway can run itself (terminal, files, database, HTTP, git). The tool's own body then never runs, and the agent never holds the credentials. Advisory mode runs your tool locally after Reinly allows it, and reports the outcome.

## CrewAI

```python
from crewai import Agent
from reinly.adapters.crewai import govern_tool

safe_delete = govern_tool(reinly, delete_path, lambda path: actions.file_delete("ws", path))
agent = Agent(role="...", goal="...", backstory="...", tools=[safe_delete])
```

The CrewAI result cache is turned off for governed tools, so every call is a decision and the audit trail matches what the agent tried. There is an example project in [`sdk-python/examples/crewai_crew/`](../../sdk-python/examples/crewai_crew/).

## AutoGen

```python
from autogen_agentchat.agents import AssistantAgent
from autogen_agentchat.conditions import MaxMessageTermination
from reinly.adapters.autogen import govern_tool, halt_termination

agent = AssistantAgent("ops", model_client=model, tools=[
    govern_tool(reinly, read_file, lambda path: actions.file_read("ws", path)),   # plain functions work
])
team = RoundRobinGroupChat([agent], termination_condition=MaxMessageTermination(20) | halt_termination())
```

The SDK's blocking calls run in a worker thread, so the event loop keeps going while a human decides. Example: [`sdk-python/examples/autogen_agent/agent.py`](../../sdk-python/examples/autogen_agent/agent.py).

## OpenAI

**Agents SDK:**

```python
from agents import Agent, function_tool
from reinly.adapters.openai import govern_function_tool

@function_tool
def run_shell(command: str) -> str: ...

agent = Agent(name="ops", tools=[govern_function_tool(reinly, run_shell, lambda command: actions.terminal(shell=command))])
```

**Chat Completions or Responses, with your own loop:**

```python
from reinly.adapters.openai import FunctionCallDispatcher

tools = FunctionCallDispatcher(reinly)
tools.register("run_shell", run_shell, lambda command: actions.terminal(shell=command))
messages += [message, *tools.chat_messages(message.tool_calls or [])]     # Chat Completions
inputs += tools.responses_items(response.output)                           # Responses API
```

Example: [`sdk-python/examples/openai_function_calling.py`](../../sdk-python/examples/openai_function_calling.py).

## Anthropic

**Your own loop:**

```python
from reinly.adapters.anthropic import ToolUseDispatcher

tools = ToolUseDispatcher(reinly)
tools.register("run_shell", run_shell, lambda command: actions.terminal(shell=command))
if response.stop_reason == "tool_use":
    messages += [{"role": "assistant", "content": response.content},
                 {"role": "user", "content": tools.tool_results(response.content)}]
```

**The SDK's tool runner:** wrap `@beta_tool` / `@beta_async_tool` functions with `govern_beta_tool`. Example: [`sdk-python/examples/anthropic_tool_use.py`](../../sdk-python/examples/anthropic_tool_use.py).

## MCP proxy mode

Put `reinly-mcp-proxy` between any MCP client (Claude Desktop, Cursor, the Agents SDK, your own) and an MCP server:

```json
{
  "mcpServers": {
    "github": {
      "command": "reinly-mcp-proxy",
      "args": ["--name", "github", "--", "npx", "-y", "@modelcontextprotocol/server-github"],
      "env": {
        "REINLY_BASE_URL": "https://reinly.example.com",
        "REINLY_API_KEY": "<the agent's Reinly key>",
        "GITHUB_PERSONAL_ACCESS_TOKEN": "<token for the real server>"
      }
    }
  }
}
```

For a remote server use `--url https://…/mcp` instead of a command.

- **What the proxy exposes:** the real server's tools, unchanged.
- **What Reinly sees:** each call becomes an `other` action on `mcp:<name>/<tool>`, with the tool's arguments as parameters. Write policies against that resource, for example `mcp:github/*` or `mcp:github/delete_*`. In Python, `McpProxy(reinly, name, build=...)` can map tools to typed actions instead.
- **Credentials:** the real server inherits the proxy's environment, but not the `REINLY_*` variables, so the agent's Reinly key isn't handed to the server.

It's advisory enforcement: the proxy governs only what goes through it. So:

- give the agent only the proxy, not the real server;
- keep the server's tokens where the agent can't read them;
- raise the client's MCP request timeout if approvals take minutes;
- remember that only tools are proxied, not resources or prompts.

## Compatibility

CI's **SDK adapters** job (`sdk-adapters` in `.github/workflows/ci.yml`) installs each framework in its own environment and runs the conformance suite and that framework's tests against the real framework. The model is scripted and the Reinly server is mocked. With `REINLY_REQUIRE_FRAMEWORKS=1`, a framework test that would be skipped fails the job instead.

| Extra | Minimum (pyproject) | CI runs |
|---|---|---|
| `langchain` | langchain-core 0.3 | 0.3.0 and latest |
| `crewai` | crewai 1.15 | the minimum and latest |
| `autogen` | autogen-core / autogen-agentchat 0.7 | the minimum and latest |
| `openai-agents` | openai-agents 0.20 | the minimum and latest |
| `anthropic` | anthropic 2.20 | the minimum and latest |
| `mcp` | mcp 1.30 (below 2) | the minimum and the latest 1.x |

The MCP Python SDK 2.x renamed FastMCP and replaced the low-level server API, so the `mcp` extra stays below 2. The proxy speaks the MCP protocol, so clients built on any SDK version can still use it. Porting the proxy to SDK 2.x is a follow-up.

Older releases aren't supported. In Phase 17 testing, they differed in the APIs the adapters or their tests use: AutoGen 0.4 has no `StaticWorkbench`, and openai-agents 0.2 has a different `ToolContext`.
