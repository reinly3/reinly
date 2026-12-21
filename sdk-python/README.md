# reinly: the Reinly Python SDK

Govern what your AI agent is allowed to do. Every tool call is checked by Reinly (policies, risk scoring, human approval) before it runs, and in gateway mode it is executed by Reinly's gateway, so the agent never holds production credentials.

```bash
pip install reinly                # standard library only, no dependencies
pip install "reinly[langchain]"   # + the LangChain adapter (also: crewai, autogen,
                                  #   openai-agents, anthropic, mcp)
```

```python
from reinly import Reinly, actions

reinly = Reinly.from_env()  # REINLY_BASE_URL, REINLY_API_KEY
status = reinly.run(actions.terminal(["pytest", "-q"]))
print(status.result)
```

- **Quickstart (10 minutes):** [`docs/sdk/quickstart.md`](../docs/sdk/quickstart.md)
- **Examples:** [`examples/plain_agent.py`](examples/plain_agent.py) runs offline against the built-in mock server; [`examples/langchain_agent.py`](examples/langchain_agent.py) shows a LangChain agent.
- **Frameworks and MCP:** [`docs/sdk/adapters.md`](../docs/sdk/adapters.md) covers LangChain, CrewAI, AutoGen, the OpenAI Agents SDK and function calling, Anthropic tool use, and `reinly-mcp-proxy` for any MCP client.
- **Testing your agent:** `reinly.testing.MockReinlyServer` is a fake Reinly API you can run in tests.

Fail closed is the only behaviour: if Reinly is unreachable, the governed call is not made and `GovernanceUnavailable` is raised.

## Development

```bash
cd sdk-python
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy && pytest
```
