# CrewAI example: a release crew under Reinly (17.2)

A one-agent crew that checks a workspace before a release. Its two tools are governed:

- `read_file` (a `file_read` action) is allowed;
- `delete_path` (a `file_delete` action) is blocked by policy. The agent is told
  "Blocked by governance ... Do not retry" and finishes without deleting anything.

```bash
pip install "reinly[crewai]"
export REINLY_BASE_URL=http://localhost:8000 REINLY_API_KEY=... REINLY_ENV=local
export OPENAI_API_KEY=...            # or set CREWAI_MODEL to any model CrewAI supports
python examples/crewai_crew/crew.py
```

Without `REINLY_BASE_URL` it uses the SDK's mock server, which allows reads and denies
deletes, so you can watch the flow offline (a model key is still needed).

`tests/frameworks/test_examples_crewai.py` runs the same crew with a scripted model, so CI
checks the whole path through CrewAI without calling a real LLM.
