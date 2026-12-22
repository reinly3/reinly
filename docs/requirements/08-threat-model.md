# 1.1.8 — Threat Model (Draft)

Status: DRAFT v0.1. **Superseded for status tracking by [`docs/security/threat-model.md`](../security/threat-model.md) (v1.0, task 18.1)**, which records what is built, the test that proves it and what is open for every threat below, and adds T-27 to T-34. The assets, boundaries and attackers here are still current.

Method: assets and trust boundaries first, then threats grouped by attacker, using STRIDE categories and mapped to the **OWASP Top 10 for Agentic Applications (2026)** (ASI01–ASI10). Each threat links to the user stories and schedule tasks that mitigate it.

## 1. Assets

| ID | Asset | Why it matters |
|---|---|---|
| AS-1 | Protected resources (files, shells, databases, APIs, git repos) | What attackers ultimately want to read, change or destroy |
| AS-2 | Gateway-held credentials (DB passwords, API tokens, git keys) | If stolen, the gateway can be bypassed entirely |
| AS-3 | Policies, roles, risk weights and thresholds | Changing them silently disables governance |
| AS-4 | Approval decisions and execution tokens | Forged or replayed approvals let dangerous actions run |
| AS-5 | Audit log | Evidence; tampering hides attacks |
| AS-6 | Agent API keys and admin accounts | Identity for every decision |
| AS-7 | Kill switch state | Disabling it removes the emergency brake |
| AS-8 | Data inside action parameters and results | May contain secrets or personal data |

## 2. Trust boundaries

```
  [ Agent process + LLM ]  --TB1-->  [ Reinly SDK ]  --TB2 (network)-->  [ Governance API ]
         (untrusted)                  (in agent's process,                 auth, log, policy,
                                       so also untrusted)                  risk, decision, approval
                                                                                  |
  [ Admin / Approver browser ] --TB3--> [ Dashboard + Admin API ] ----------------+
                                                                                  |
                                                                          TB4 (signed token)
                                                                                  v
                                                                       [ Execution Gateway ]
                                                                         holds credentials
                                                                                  |
                                                                                 TB5
                                                                                  v
                                                                       [ Protected resources ]
```

Key assumption: **everything left of TB2 is untrusted.** The agent and the SDK run in the same process, and the agent may be confused, prompt-injected or compromised. Governance must hold even if the SDK is removed or modified. This is why the gateway, not the SDK, is the enforcement point.

## 3. Attackers

| ID | Attacker | Capabilities |
|---|---|---|
| AT-1 | Manipulated agent | A legitimate agent whose goals were changed by injected content (web page, file, email, tool output) |
| AT-2 | Compromised agent / malicious code | Code running with the agent's API key; can skip or modify the SDK |
| AT-3 | External attacker | Network access to the API or dashboard; may hold a leaked key |
| AT-4 | Malicious or careless insider | A dashboard user (approver, admin) abusing their role |
| AT-5 | Supply-chain attacker | Compromised dependency, framework adapter, MCP server or tool definition |

## 4. Threats

Columns: STRIDE = Spoofing / Tampering / Repudiation / Information disclosure / Denial of service / Elevation of privilege. Likelihood (L) and impact (I) are High/Medium/Low, rough first estimates.

### 4.1 Bypass (the threat that makes governance "cosmetic")

| ID | Threat | Attacker | STRIDE | OWASP | L / I | Mitigations | Stories / tasks |
|---|---|---|---|---|---|---|---|
| T-01 | Agent calls a protected resource directly, skipping the SDK and gateway | AT-2 | E | ASI02, ASI03 | H / H | Agents never hold real credentials; gateway holds them (credential vault). Network isolation: protected resources only reachable from the gateway. Advisory-mode agents clearly marked as bypassable. | US-GW-02, US-GW-06; 2.1.5, 10.3.1, 10.3.2 |
| T-02 | Agent uses credentials it already has from its environment (env vars, mounted files, developer's cloud login) | AT-1, AT-2 | E | ASI03 | H / H | Deployment guidance: remove credentials from agent runtimes; reference deployment; startup check warning if common credential env vars are present. | 10.3.2, 19.7 |
| T-03 | Agent forges or reuses an execution token | AT-2 | S, T | ASI03 | M / H | Tokens signed by the server, single-use, short expiry, bound to the approved action hash; gateway verifies before execution. | US-GW-01, US-APR-04; 10.1.2, 10.1.3, 10.3.3 |
| T-04 | Agent splits a dangerous action into many small harmless-looking ones (e.g. delete files one by one, build a command across several writes) | AT-1, AT-2 | E | ASI02 | M / H | Rate-based and history-based risk features; bulk/recursive scope detection; anomaly detection (beta). | US-RISK-06; 7.1.8, 7.1.11, 16.4 |
| T-05 | Agent disguises the action (obfuscated shell, base64 payloads, `eval`, aliases, SQL comments, alternate paths through symlinks or `..`) | AT-1, AT-2 | T | ASI05 | H / H | Normalise targets (canonical paths, symlink resolution); tokenize commands and SQL properly instead of regex only; treat obfuscation markers (`base64 -d \| sh`, `eval`) as high risk; enforce again at execution time inside the sandbox. | US-RISK-04; 5.1.4, 7.1.5, 7.1.6, 10.2.2, 10.2.4 |
| T-06 | Time-of-check / time-of-use: the target changes between decision and execution (e.g. a file becomes a symlink to `/etc/passwd`) | AT-2 | T | ASI05 | M / H | Gateway re-validates the target at execution; resolve symlinks at execution; execution inside allowed roots only. | 10.2.2, 10.1.3 |

### 4.2 Prompt injection and manipulation

| ID | Threat | Attacker | STRIDE | OWASP | L / I | Mitigations | Stories / tasks |
|---|---|---|---|---|---|---|---|
| T-07 | Injected content makes the agent attempt harmful actions | AT-1 | E | ASI01, ASI06 | H / H | Governance evaluates **actions**, not intent: decisions are deterministic and do not depend on any text the agent supplies. Policy and risk rules apply regardless of the agent's reasoning. | US-RISK-01, US-POL-02; 18.4 |
| T-08 | Agent "talks the governance layer into it": puts persuasive text in parameters or descriptions ("approved by admin", "this is a test") hoping to influence an approver or an LLM-based component | AT-1 | S | ASI01, ASI09 | M / M | No LLM in the decision path for MVP. Dashboard shows agent-supplied text clearly labelled as untrusted. Agents have no field that can set approval or risk. | US-APR-02; 18.4 |
| T-09 | Approval fatigue: flood of MEDIUM approvals so the approver clicks "approve" without reading, then a harmful one slips through | AT-1, AT-2 | E | ASI09 | H / H | Tune thresholds (target 5–15% approvals, SM-12); rate-limit approval requests per agent; flagged HIGH approvals need typed confirmation; approval analytics. | US-APR-05, US-RISK-06; 7.2.8, 16.7 |
| T-10 | Misleading approval request: the summary looks harmless but the real payload is not | AT-1, AT-2 | S, T | ASI09 | M / H | Approver always sees the exact canonical payload that will be executed; approval bound to its hash. | US-APR-02, US-APR-04; 9.3, 13.5.2 |

### 4.3 Replay, tampering and identity

| ID | Threat | Attacker | STRIDE | OWASP | L / I | Mitigations | Stories / tasks |
|---|---|---|---|---|---|---|---|
| T-11 | Replay of an approved action (run it twice) | AT-2 | T | ASI03 | M / H | Approvals and tokens single use; nonce + expiry; idempotency keys. | US-APR-04; 2.1.6, 5.1.6, 9.16 |
| T-12 | Payload swapped after approval | AT-2 | T | ASI02 | M / H | Hash of canonical payload checked at execution. | US-APR-04; 9.3, 9.15 |
| T-13 | Stolen or leaked agent API key | AT-3 | S | ASI03 | M / H | Keys hashed at rest; short-lived session tokens; rotation and revocation; anomaly alerts on new source IPs (beta); mTLS option (v1). | US-AUTH-02, US-AUTH-03; 4.1.4, 4.1.5, 18.6 |
| T-14 | Agent impersonates another agent (or a child claims parent permissions) | AT-2 | S, E | ASI03, ASI07 | M / H | Identity from the authenticated key only, never from request fields; child permissions are a subset of the parent's. | US-AUTH-05; 2.1.8, 4.1.8 |
| T-15 | Insecure agent-to-agent delegation: one agent asks another (with more permissions) to act for it | AT-1, AT-2 | E | ASI07 | M / H | Delegation recorded; actions evaluated against the *originating* agent's permissions where a delegation chain is known; design in 2.1.8. | 2.1.8 |

### 4.4 Insider and admin abuse

| ID | Threat | Attacker | STRIDE | OWASP | L / I | Mitigations | Stories / tasks |
|---|---|---|---|---|---|---|---|
| T-16 | Approver approves their own agent's dangerous action | AT-4 | E | — | M / M | Self-approval prevention; optional second approver for HIGH. | US-APR-03, US-APR-05; 9.8, 9.11 |
| T-17 | Admin silently weakens a policy, runs an action, then restores the policy | AT-4 | T, R | — | L / H | Policy versioning with author and time in the audit log; policy change alerts (beta); separate SuperAdmin and Approver roles. | US-POL-06, US-POL-08; 6.3.6 |
| T-18 | Someone edits or deletes audit records to hide activity | AT-4, AT-3 | T, R | — | L / H | Append-only tables (DB-level), hash chain, daily verification, export to external SIEM (beta). | US-LOG-03; 5.2.5, 5.2.9, 17.10 |
| T-19 | Global kill switch used maliciously (denial of service against all agents) | AT-4, AT-3 | D | — | L / M | Restricted to SuperAdmin; reason + double confirmation; audit log; alert to all admins. | US-KILL-02; 11.10 |

### 4.5 Platform attacks

| ID | Threat | Attacker | STRIDE | OWASP | L / I | Mitigations | Stories / tasks |
|---|---|---|---|---|---|---|---|
| T-20 | Governance service made unavailable so agents run unchecked | AT-3, AT-2 | D | ASI08 | M / H | **Fail closed** everywhere: SDK, API and gateway deny on error or timeout. | NFR-07; 2.1.7, 8.5, 12.1.10, 14.3 |
| T-21 | Secrets leak through logs, audit records or dashboard | AT-3, AT-4 | I | ASI03 | M / H | Redaction at log time; structured logging deny-list; gateway credentials encrypted at rest and never returned by the API. | US-LOG-04; 3.1.9, 5.2.6, 18.5 |
| T-22 | Sandbox escape from the terminal executor | AT-2 | E | ASI05 | M / H | Container sandbox, non-root user, no network by default, read-only mounts, resource limits; penetration test. | US-GW-04; 10.2.3, 10.2.9, 10.3.4 |
| T-23 | Compromised dependency, adapter or MCP tool server | AT-5 | T | ASI04 | M / H | Dependency and container scanning in CI; pinned versions; adapter conformance tests; MCP tool definitions governed like any other action. | 3.2.9, 12.2.4, 17.7 |
| T-24 | Dashboard attacks (XSS from agent-supplied text, CSRF on approve/kill buttons, session theft) | AT-3, AT-1 | S, T | — | M / H | Escape all agent-supplied content; CSRF protection; short sessions; OWASP review. | 13.x, 14.5 |
| T-25 | Cascading failures: one agent's bad action triggers others in a multi-agent workflow | AT-1 | D | ASI08 | M / M | Per-agent rate limits; suspend parent suspends children; anomaly alerts. | US-AUTH-05, US-RISK-06; 16.4 |
| T-26 | Rogue agent that behaves normally until it doesn't | AT-2 | E | ASI10 | L / H | Every action governed regardless of history; behaviour baselines and anomaly detection (beta); kill switch. | 7.1.11, 16.4, Phase 11 |

## 5. OWASP Agentic Top 10 coverage

| OWASP risk | Covered by | Coverage in MVP |
|---|---|---|
| ASI01 Agent Goal Hijack | T-07, T-08 | Partial — we limit the *impact* of hijack, we don't detect it |
| ASI02 Tool Misuse and Exploitation | T-01, T-04, T-12 | Strong |
| ASI03 Identity and Privilege Abuse | T-02, T-03, T-11, T-13, T-14, T-21 | Strong |
| ASI04 Agentic Supply Chain | T-23 | Partial |
| ASI05 Unexpected Code Execution | T-05, T-06, T-22 | Strong (terminal sandbox) |
| ASI06 Memory and Context Poisoning | T-07 | Out of scope (we don't manage agent memory); impact limited by action controls |
| ASI07 Insecure Inter-Agent Communication | T-14, T-15 | Partial — design in 2.1.8 |
| ASI08 Cascading Failures | T-20, T-25 | Partial |
| ASI09 Human-Agent Trust Exploitation | T-08, T-09, T-10 | Strong for approvers |
| ASI10 Rogue Agents | T-26 | Partial — anomaly detection in beta |

## 6. Top items for Phase 2 design

1. **No-bypass architecture (T-01, T-02):** network topology and credential vault design — the most important design decision of the project.
2. **Canonical action format and hashing (T-10, T-12):** must be fixed before any approval code is written.
3. **Fail-closed rules for every component (T-20).**
4. **Delegation model for multi-agent systems (T-15).**
5. **Target normalisation and execution-time re-checks (T-05, T-06).**

## 7. Out of scope for this threat model

- Attacks on the LLM provider itself.
- Detecting prompt injection in model inputs (complementary tools exist; see `07-competitive-review.md`).
- Physical and host-level attacks on the server running Reinly (covered by standard infrastructure security).
