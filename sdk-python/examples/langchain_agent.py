"""A LangChain agent with governed tools (task 12.2.3).

    pip install "reinly[langchain]" langchain-openai langgraph
    export REINLY_BASE_URL=... REINLY_API_KEY=... OPENAI_API_KEY=...
    python examples/langchain_agent.py

The model sees the same tools as before. Each call goes to Reinly first:

* allowed  -> runs (here through Reinly's gateway, so the agent never holds credentials);
* blocked  -> the model gets "Blocked by governance ... Do not retry this action." and
              carries on with something else;
* unavailable -> the error stops the run (no silent fallback).
"""

from __future__ import annotations

from langchain_core.tools import tool

from reinly import Reinly, actions
from reinly.adapters.langchain import UsageCallback, govern_tool


@tool
def run_tests(path: str) -> str:
    """Run the test suite for a path in the repository."""
    raise NotImplementedError("executed by the Reinly gateway in gateway mode")


@tool
def query_orders(customer_id: int) -> str:
    """Look up a customer's recent orders."""
    raise NotImplementedError("executed by the Reinly gateway in gateway mode")


def main() -> None:
    from langchain_openai import ChatOpenAI
    from langgraph.prebuilt import create_react_agent

    reinly = Reinly.from_env(framework="langchain")
    reinly.watch_kill_switch()  # stop locally as soon as an admin hits the kill switch

    governed = [
        govern_tool(
            reinly, run_tests, lambda path: actions.terminal(["pytest", "-q", path]), mode="gateway"
        ),
        govern_tool(
            reinly,
            query_orders,
            lambda customer_id: actions.db_query(
                "orders_db",
                "SELECT * FROM orders WHERE customer_id = $1",
                params=[customer_id],
                max_rows=20,
            ),
            mode="gateway",
        ),
    ]
    agent = create_react_agent(ChatOpenAI(model="gpt-4o-mini"), governed)
    result = agent.invoke(
        {"messages": [("user", "Run the tests in tests/unit and show customer 42's orders")]},
        config={"callbacks": [UsageCallback(reinly)]},
    )
    print(result["messages"][-1].content)
    reinly.close()  # flushes buffered token usage


if __name__ == "__main__":
    main()
