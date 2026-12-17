# sdk-python — Reinly Python SDK

The library agent developers install (`pip install reinly`) to govern their agents' actions: a client, a `@governed` decorator, approval waiting and framework adapters (LangChain first).

Status: **empty skeleton**. SDK work starts in schedule Phase 12. It must stay framework-independent: adapters live in `reinly.adapters.<framework>` and their framework packages are optional extras, never core dependencies.

```bash
cd sdk-python
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
make -C .. check-sdk
```
