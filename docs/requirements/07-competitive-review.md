# 1.1.7 — Competitive Review

Status: DRAFT. Researched December 2026 from public sources (listed at the end). Product features change fast; re-check before any external pitch.

## Summary

The "governance vs observability" differentiator in our overview is **still valid against observability tools**, but **no longer unique** in the market. Since mid-2026 several products enforce policy on agent actions before execution:

- **Microsoft Agent Governance Toolkit (AGT)** — open source, MIT licence, and the closest match to our feature list (policy engine, approvals, kill switch, many framework adapters).
- **Drata AI Agent Governance** — commercial, aimed at enterprise compliance teams.
- Guardrail libraries (NVIDIA NeMo Guardrails, Snyk/Invariant) now check tool calls too.

**Where Reinly can still be clearly different:**

1. **A non-bypassable execution gateway.** AGT and most SDK-based tools run *inside the agent's process* and decide whether a call may go ahead; the agent still holds the credentials and could call the resource directly. Reinly's gateway holds the credentials and performs the action, so an agent that skips the SDK simply cannot reach protected resources. One research system (Aegis) explicitly lists SDK bypass as out of scope — this is the gap.
2. **Approval bound to the exact action** (payload hash + single-use execution token), not just "a human said yes to something like this".
3. **A self-hosted control plane for small engineering teams**: one `docker compose up`, a dashboard, approvals, audit — without an enterprise compliance platform.
4. **Coding and ops agents first**: deep analysis of shell commands, SQL, file paths and git operations, which matter most for the agents developers run today.

**Recommendation (feeds OQ-01):** position Reinly as "the execution gateway for AI agents" rather than "an agent governance SDK". Keep policy compatibility in mind (export to OPA/Cedar, or accept AGT-style YAML) so teams using AGT for in-process checks can add Reinly for enforcement rather than choose between them.

## Landscape

### Category 1 — Runtime governance / policy enforcement (direct competitors)

| Product | Type | What it does | Overlap with Reinly | Gaps / our angle |
|---|---|---|---|---|
| **Microsoft Agent Governance Toolkit** | Open source (MIT) | Policy engine that intercepts agent actions before execution (YAML, OPA Rego and Cedar policies), identity/trust between agents, execution rings with resource limits, kill switch, approval workflows with quorum, compliance grading. Adapters for LangChain, CrewAI, Google ADK, OpenAI Agents SDK, LlamaIndex, LangGraph, PydanticAI and others; SDKs in Python, TypeScript, Rust, Go and .NET. | Very high: policy, approvals, kill switch, framework independence. | Runs as in-process libraries, so enforcement depends on the agent using it. No dashboard or cost tracking mentioned in the announcement. Large surface area may be heavy for small teams. |
| **Drata AI Agent Governance** | Commercial (early access June 2026, limited availability August 2026) | Inline sensor discovers agents (including unregistered ones), maps owner/identity/permissions; evaluates every action against policy and blocks violations inline; policies written as plain-English intent; tamper-evident decision log mapped to compliance frameworks (ISO 42001, EU AI Act). | High on policy enforcement and audit. | Aimed at enterprise compliance buyers inside the Drata platform; pricing not public. Less focus on developer SDKs and execution sandboxing. Agent discovery is a feature we don't plan (out of scope). |
| **Preloop** | Commercial | Intercepts risky agent actions (deployments, refunds, data changes) and routes them for approval via mobile, Slack or Teams. | Approval workflow. | Narrower: approvals rather than full policy/risk/gateway. |
| **Obsidian Security** (agent approvals) | Commercial | Human-in-the-loop approvals for agent actions; enforcement currently for Claude and Microsoft Copilot, discovery for other platforms. | Approvals, SaaS agent governance. | Tied to specific agent platforms; SaaS-security focus. |

### Category 2 — Guardrails and AI security (adjacent)

| Product | What it does | Relation to Reinly |
|---|---|---|
| **NVIDIA NeMo Guardrails** (open source) | Programmable rails for LLM apps and agents: jailbreak and content checks, tool-call validation of names/arguments before execution; Python SDK, server and gateway modes; a Red Hat integration applies it to MCP tool traffic at a gateway. | Overlaps on tool-call checks; strongest on content and prompt safety, which we leave out of scope (OQ-12). Possible integration partner rather than competitor. |
| **Snyk (Invariant Labs)** | Snyk acquired Invariant Labs in June 2025: guardrails layer for agents, contextual security rules, MCP server scanning, research on tool poisoning. Now part of Snyk's AI Trust Platform. | Overlaps on runtime rules for agents; Snyk sells a broad AppSec platform. Their research (tool poisoning, MCP rug pulls) is useful input for our threat model. |
| Prompt-injection detectors (e.g. Lakera, Prompt Security) | Classify prompts and content for injection or unsafe content. | Complementary: they inspect text, we control actions. |

### Category 3 — Observability (what our overview positions against)

| Product | What it does | Relation to Reinly |
|---|---|---|
| LangSmith, Langfuse, Arize Phoenix, AgentOps, Datadog LLM Observability, Helicone, Braintrust, Galileo | Tracing, evaluation, cost/latency monitoring of LLM calls and agent runs. | They record what happened; they don't stop actions. Reinly should **export to** them (OpenTelemetry) rather than replace them. Cost tracking (Phase 15) overlaps with their token/cost views — keep ours minimal and tied to budgets/auto-suspend, which they don't enforce. |

### Category 4 — Research systems worth learning from

- **Aegis** (arXiv 2603.12621): SDK instruments 14 frameworks; a gateway runs extract → scan → policy and returns allow/block/pending. Reports 8.3 ms median interception latency, which supports our NFR targets. States that attacks bypassing the SDK are not defended — the gap our gateway closes.
- **"No Decision Without a Record"** (arXiv 2611.40782): fail-closed evidence completeness in an agent policy decision point — directly relevant to our "log before evaluate, fail closed" rule (US-LOG-01).
- **AgentKernel** (arXiv 2609.29647): argues that SDK-based governance platforms, including AGT, are not external, non-bypassable boundaries. Supports our positioning.

## Feature comparison

✓ = yes · ◐ = partial / limited · ✗ = no / not mentioned · ? = unknown

| Capability | Reinly (planned) | MS AGT | Drata | NeMo Guardrails | Observability tools |
|---|---|---|---|---|---|
| Pre-execution policy enforcement | ✓ | ✓ | ✓ | ◐ (tool-call checks) | ✗ |
| Risk score with explanation | ✓ | ? | ? | ✗ | ✗ |
| Human approval | ✓ | ✓ | ? | ✗ | ✗ |
| Approval bound to exact payload, single use | ✓ | ? | ? | ✗ | ✗ |
| Kill switch (per agent + global) | ✓ | ✓ | ? | ✗ | ✗ |
| Execution gateway holding credentials (non-bypassable) | ✓ | ◐ (sandboxing, in-process) | ? | ◐ (gateway mode for MCP) | ✗ |
| Tamper-evident audit log | ✓ | ◐ | ✓ | ✗ | ✗ |
| Admin dashboard | ✓ | ✗ (not mentioned) | ✓ | ✗ | ✓ |
| Cost tracking + budgets | ✓ (beta) | ✗ | ✗ | ✗ | ◐ (tracking, no enforcement) |
| Framework adapters | LangChain (MVP) → 5+ (beta) | 10+ | Platform connectors | LangChain, LangGraph, LlamaIndex | Many |
| Self-hosted | ✓ | ✓ | ✗ | ✓ | Some |
| Open source | OQ-03 | ✓ MIT | ✗ | ✓ | Some |

## Implications for our plan

1. **Answer OQ-01 before Phase 2.** If we keep our own policy engine, design the format so it can export to OPA/Cedar later (relevant to roadmap item 20.5).
2. **Prioritise the gateway and approval binding** — they are the differentiators; never cut them (already in `04-mvp-scope.md`).
3. **Consider moving MCP proxy mode earlier** (OQ-13). Competitors and Red Hat/NVIDIA are focusing on MCP tool traffic.
4. **Use the OWASP Top 10 for Agentic Applications (2026)** as the threat taxonomy (done in `08-threat-model.md`); competitors and buyers use it as a checklist.
5. **Ship an OpenTelemetry exporter** so Reinly fits alongside existing observability tools instead of competing with them.
6. **Track AGT closely.** It is free, Microsoft-backed and broad. If it adds an out-of-process gateway, our main differentiator narrows; re-run this review at M4.

## Sources

- Microsoft Open Source Blog — Introducing the Agent Governance Toolkit: https://opensource.microsoft.com/blog/?p=98400
- Microsoft Developer Blog — Securing MCP: a control plane for agent tool execution: https://developer.microsoft.com/blog/securing-mcp-a-control-plane-for-agent-tool-execution/
- Drata — Introducing AI Agent Governance: https://drata.com/blog/introducing-ai-agent-governance
- Drata product page: https://drata.com/products/agent-governance
- Drata press release (limited availability, Aug 2026): https://drata.com/about/news/drata-extends-trust-management-platform-to-continuously-monitor-and-govern-ai-agents
- Snyk acquires Invariant Labs: https://snyk.io/news/snyk-acquires-invariant-labs-to-accelerate-agentic-ai-security-innovation
- NVIDIA NeMo Guardrails docs: https://docs.nvidia.com/nemo/guardrails/
- Red Hat — Securing AI agent tool calls at the gateway with NeMo Guardrails: https://developers.redhat.com/articles/2026/12/02/securing-ai-agent-tool-calls-at-the-gateway-with-nemo-guardrails
- Preloop (Product Hunt): https://www.producthunt.com/products/preloop
- Obsidian Security — Human-in-the-loop agent approvals: https://www.obsidiansecurity.com/academy/human-in-the-loop-agent-approvals
- Aegis (arXiv 2603.12621): https://arxiv.org/html/2603.12621v1
- No Decision Without a Record (arXiv 2611.40782): https://arxiv.org/pdf/2611.40782
- AgentKernel (arXiv 2609.29647): https://arxiv.org/pdf/2609.29647
- Agent observability landscape overview (morphllm): https://www.morphllm.com/ai-agent-observability-tools
- OWASP Top 10 for Agentic Applications: https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications/
