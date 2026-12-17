# 1.2.3 — Coding Standards, Linters, Formatters and Pre-commit Hooks

Status: PROPOSED.

## Tools

| Area | Tool | Config | Enforced in |
|---|---|---|---|
| Python formatting | Ruff formatter (Black-compatible) | `ruff.toml` | pre-commit, CI |
| Python linting | Ruff (pycodestyle, pyflakes, isort, bugbear, pyupgrade, bandit security rules, naming, simplify) | `ruff.toml` | pre-commit, CI |
| Python types | mypy `--strict` | each package's `pyproject.toml` | CI |
| Python tests | pytest + pytest-cov | each package's `pyproject.toml` | CI |
| TypeScript (dashboard) | ESLint + Prettier + `tsc --noEmit` | added in 13.1.1 | CI (from 13.1.1) |
| Secrets | gitleaks | `.gitleaks.toml` | pre-commit, CI |
| General hygiene | pre-commit-hooks (whitespace, EOF, YAML/TOML/JSON syntax, merge markers, large files, private keys, no commits to `main`) | `.pre-commit-config.yaml` | pre-commit |
| Editor basics | EditorConfig | `.editorconfig` | editors |

Setup once per clone:

```bash
make install   # editable installs + pre-commit
make hooks     # installs the git hook
pre-commit run --all-files
```

Run `pre-commit autoupdate` occasionally (Dependabot does not update hook versions).

## Python conventions

- **Python 3.11+**, type hints everywhere; mypy strict must pass. Avoid `Any` and `# type: ignore` (if unavoidable, add the error code and a reason).
- **Line length 100.** Double quotes. Imports sorted by Ruff.
- **Layout:** `src/` layout per package; tests mirror the module structure under `tests/unit/` and `tests/integration/`.
- **Naming:** `snake_case` functions and variables, `PascalCase` classes, `UPPER_CASE` constants. Modules named after what they contain (`policy_matcher.py`, not `utils.py`).
- **Errors:** raise specific exceptions from a package-level hierarchy (defined in 2.2.8); never `except Exception: pass`. Every error returned by the API has a stable machine-readable code.
- **Logging:** structured JSON logging via the standard `logging` module (set up in 3.1.9). Never log secrets, tokens, raw action parameters or full request bodies; use the redaction helper.
- **Configuration:** from environment variables (prefix `REINLY_`) via a typed settings object; no hard-coded URLs, credentials or magic numbers.
- **Docstrings:** required for public modules, classes and functions (Google style). Explain *why*, not just *what*.
- **Dependencies:** keep the SDK's core dependencies minimal; framework adapters are optional extras (`pip install reinly[langchain]`). New runtime dependencies need a line in the PR description explaining why.

## Security-critical code (decision path)

Applies to `auth`, `log`, `policy`, `risk`, `decision`, `approval`, `gateway`, `kill`.

- **Fail closed.** Any exception, timeout or unexpected state results in deny / block. Write a test for each failure path.
- **Default deny.** If no rule matches, the answer is deny.
- **Deterministic.** No randomness or wall-clock dependence in decisions (inject a clock in tests).
- **Constant-time comparison** for keys, tokens and hashes (`hmac.compare_digest`).
- **Never trust agent-supplied fields** for identity, approval status, risk or policy selection.
- **Canonicalise before hashing or matching** (paths, URLs, commands, JSON key order).
- Two approvals required on PRs (see `BRANCHING_AND_REVIEWS.md`).

## Testing standards

- Unit tests for all new logic; integration tests (marked `@pytest.mark.integration`) for database, Redis and HTTP behaviour.
- Coverage target: **≥ 90% lines on the decision path**, ≥ 80% elsewhere (SM-19).
- Tests must be deterministic and independent; no sleeps for synchronisation.
- **Never weaken a test to make it pass**: do not delete assertions, mark failing tests skip/xfail, or edit expected values to match new output unless the PR explains why the old expectation was wrong.

## TypeScript conventions (dashboard, from 13.1.1)

- `strict: true` in `tsconfig.json`; no `any` without a comment.
- Function components and hooks; colocate component, styles and tests.
- API client generated from the OpenAPI spec (13.1.3); no hand-written fetch calls to the API.
- All agent-supplied text is rendered as text, never as HTML (XSS — threat T-24).
