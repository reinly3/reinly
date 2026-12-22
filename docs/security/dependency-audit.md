# Dependency and license audit (task 18.16)

- **Date:** 2026-12-22.
- **Scope:** the runtime dependencies of everything we ship:
  - the API and gateway (`reinly-server`);
  - the Python SDK (`reinly`) and its optional framework extras;
  - the TypeScript SDK (`@reinly/sdk`);
  - the dashboard bundle.
- **Not in scope:** development tools (pytest, ruff, vite and so on). They aren't distributed.

## 1. Licenses

`scripts/license_audit.py` walks each package's runtime dependency closure and classifies each declared license:
- **allowed:** permissive licenses, plus MPL-2.0, whose copyleft is per file;
- **review:** LGPL, EPL, or unknown;
- **denied:** GPL, AGPL, SSPL, BUSL, Commons Clause or Elastic. A denied license fails CI.

The audit now runs in CI: the `Dependency audit` job covers the Python packages and the `dashboard` job covers the npm bundle. Its table goes to the job summary.

| Package | Runtime dependencies | Allowed | Review | Denied |
|---|---|---|---|---|
| `reinly-server` (API + gateway) | 64 | 64 | 0 | 0 |
| `reinly` (Python SDK, core) | 0 (standard library only) | — | — | — |
| `@reinly/sdk` (TypeScript SDK) | 0 | — | — | — |
| Dashboard bundle | 14 | 14 | 0 | 0 |
| Python SDK extras: `langchain-core`, `autogen-agentchat`, `openai-agents`, `anthropic`, `mcp` | 32, 10, 39, 15, 28 | all | 0 | 0 |
| Python SDK extra: `crewai` | 87 | 84 | 3 | 0 |

**Licenses found in `reinly-server`:**
- MIT: 26
- Apache-2.0: 16
- BSD-2/3-Clause: 14
- dual or combined permissive licenses (for example Apache-2.0 OR BSD, MIT AND PSF-2.0), PSF-2.0 and MIT-0: 7
- MPL-2.0: 1 (`certifi`, the CA bundle; used unmodified, so the only obligation is keeping its notice)

**The three "review" items** under `crewai` are `cel-python`, `crewai-cli` and `crewai-core`, which publish no license metadata. They are installed only when a user chooses the CrewAI extra; we don't bundle them. CrewAI itself is MIT. Check these before shipping anything that bundles CrewAI.

**Our own license is still undecided** (OQ-03, 19.11). Every dependency found is compatible with either open-source or closed distribution.

## 2. Vulnerabilities and updates

| Mechanism | Covers | Status |
|---|---|---|
| `pip-audit` in CI | `reinly-server`, `reinly` | Running; fails on a known vulnerability |
| `npm audit --audit-level=high` in CI | Dashboard | Running |
| Trivy image scan in CI and CD | API container (OS packages and Python) | Running; fails on fixable CRITICAL/HIGH |
| Dependabot version updates | GitHub Actions, pip (backend, SDK), Docker | Running |
| Dependabot version updates for **npm** (dashboard, TypeScript SDK) | — | **Added in this PR** |
| Dependabot **security alerts** | All ecosystems | **Disabled in the repository settings.** A repository admin needs to enable them (Settings → Code security) |
| Framework adapters, oldest and newest supported version | CI `sdk-adapters` matrix | Running; caught the MCP 2.0 break in Phase 17 (extra pinned below 2) |

## 3. Findings

| ID | Finding | Severity | Action |
|---|---|---|---|
| D-1 | Dependabot security alerts are disabled, so a new CVE in a dependency is only noticed when CI next runs `pip-audit`/`npm audit` | Medium | **Human:** enable Dependabot alerts and security updates |
| D-2 | The API image installs `reinly-server` with `>=` version ranges and no lock file, so two builds of the same commit can contain different dependency versions | Medium | Follow-up: generate a lock file (`uv pip compile` or `pip-compile`) for the image and update it through Dependabot. Needs a team decision on the tool |
| D-3 | npm packages had no automatic update PRs | Low | Fixed here (`.github/dependabot.yml`) |
| D-4 | `mcp` 2.x changed its server API; the extra is pinned to `>=1.30,<2` | Low | Follow-up: port `reinly-mcp-proxy` to MCP 2.x |
| D-5 | Three transitive CrewAI packages have no license metadata | Low | Documented (§1); review before bundling |

**Updating versions.** This environment has no network access to PyPI or npm, so I couldn't bump versions here. With `>=` ranges, CI already installs the newest releases on every run (D-2 is the other side of that), and the adapter matrix tests the newest release of each framework weekly through Dependabot.
