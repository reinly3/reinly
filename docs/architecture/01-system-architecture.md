# 2.1.1 — High-Level Architecture

Status: DRAFT for design review (M1). Based on the proposed answers to OQ-01, OQ-05, OQ-06 and OQ-16 in `docs/requirements/01-open-questions.md`. If the team decides differently, the affected sections are marked.

## 1. Big picture

Reinly has a **control plane**, which decides, and a **data plane**, which executes. Agents can only talk to the control plane. Only the data plane can reach protected resources, and only with a signed, single-use token from the control plane.

```mermaid
flowchart LR
    subgraph AgentZone["Agent zone (untrusted)"]
        A1["AI agent<br/>(LangChain / CrewAI / custom)"]
        SDK["Reinly Python SDK<br/>@governed, adapters"]
        A1 --> SDK
    end

    subgraph Control["Control plane: Governance API (modular monolith)"]
        direction TB
        AUTH["Auth & Agent Registry"]
        KILL["Kill Switch"]
        INTAKE["Action Intake<br/>validate + normalise + hash"]
        LOG["Action Logger<br/>+ Audit Log (hash chain)"]
        POL["Policy Engine + RBAC"]
        RISK["Risk Engine"]
        DEC["Decision Engine"]
        APR["Approval Service"]
        TOK["Token Signer<br/>(Ed25519)"]
        EVT["Event Publisher<br/>(outbox → Redis Streams)"]
        ADM["Admin API"]
    end

    subgraph Data["Data plane (isolated network)"]
        GW["Execution Gateway<br/>verifies token, holds credentials"]
        VAULT[("Credential vault<br/>(gateway-only schema)")]
        subgraph Exec["Executors"]
            FX["File"]
            TX["Terminal<br/>(sandbox containers)"]
            DX["Database"]
            HX["HTTP/API"]
            GX["Git"]
        end
        GW --> VAULT
        GW --> Exec
    end

    subgraph Res["Protected resources"]
        R1[("Files / repos")]
        R2[("Databases")]
        R3["External APIs"]
    end

    subgraph Stores["Platform stores"]
        PG[("PostgreSQL")]
        RD[("Redis")]
    end

    DASH["Admin Dashboard<br/>(React SPA)"]
    HUM(["Admin / Approver / Auditor"])

    SDK -- "HTTPS /v1 (API key → agent token)" --> AUTH
    AUTH --> KILL --> INTAKE --> LOG --> POL --> RISK --> DEC
    DEC --> APR
    DEC --> TOK
    TOK -- "signed execution token<br/>(internal network only)" --> GW
    FX --> R1
    GX --> R1
    DX --> R2
    HX --> R3
    TX -. "no network by default" .- R1

    Control --- PG
    Control --- RD
    EVT --> RD
    HUM --> DASH -- "HTTPS /v1/admin + SSE" --> ADM
    ADM --> APR
    ADM --> POL
    ADM --> KILL
```

## 2. Components

| Component | Responsibility | Lives in | Schedule phase | User stories |
|---|---|---|---|---|
| **Python SDK** | Wraps agent tools (`@governed`), builds canonical actions, calls the API, waits for approvals, raises typed exceptions, fails closed | Agent process | 12 | US-SDK-* |
| **Auth & Agent Registry** | Agents, API keys (hashed), short-lived agent tokens, admin users, sessions | Governance API | 4 | US-AUTH-* |
| **Kill Switch** | Per-agent and global stop state (Redis + DB); checked first on every request and again by the gateway | Governance API + Gateway | 11 | US-KILL-* |
| **Action Intake** | Validates the canonical action schema, normalises targets (paths, URLs, SQL, commands), computes the action hash, applies idempotency | Governance API | 5 | US-LOG-01 |
| **Action Logger / Audit Log** | Writes the action record *before* evaluation; append-only hash-chained audit log | Governance API + PostgreSQL | 5 | US-LOG-* |
| **Policy Engine + RBAC** | Evaluates policies and role permissions; deny overrides; default deny | Governance API | 6 | US-POL-* |
| **Risk Engine** | Extracts features, applies weighted rules, gives a 0–100 score, a category and an explanation | Governance API | 7 | US-RISK-* |
| **Decision Engine** | Combines policy result + risk category + kill state into one outcome; persists it with reasoning | Governance API | 8 | — |
| **Approval Service** | Creates approval requests bound to the action hash; TTL; approver rules; resume | Governance API | 9 | US-APR-* |
| **Token Signer** | Issues single-use Ed25519-signed execution tokens bound to action hash and decision | Governance API | 10 | US-GW-01 |
| **Execution Gateway** | Separate service. Verifies the token, re-checks the kill switch and payload hash, injects credentials, runs the executor, returns the result | Data plane | 10 | US-GW-* |
| **Executors** | One plugin per resource type; sandboxed; timeouts and limits | Gateway | 10 | US-GW-03/04 |
| **Event Publisher** | Transactional outbox → Redis Streams → SSE for the dashboard and SDK control channel | Governance API | 5, 11, 13 | US-DASH-02 |
| **Admin API** | Dashboard backend: agents, policies, approvals, kill switch, audit, metrics | Governance API | 4–13 | — |
| **Dashboard** | React SPA for admins, approvers, auditors | Browser | 13 | US-DASH-* |
| **Cost Tracker** | Usage ingestion, pricing, budgets (beta) | Governance API | 15 | US-COST-* |

## 3. Key architectural decisions

| Decision | Document |
|---|---|
| Modular monolith for the control plane, with a separate gateway service and separate sandbox runners | [ADR-0004](adr/0004-deployment-topology.md) |
| No-bypass strategy: gateway-held credentials, network isolation, signed tokens | [ADR-0005](adr/0005-no-bypass-gateway.md) |
| Approval binding: JCS-canonical payload hash + nonce + expiry + single-use token | [ADR-0006](adr/0006-approval-binding.md) |
| Own YAML policy format, deny-overrides, default deny, designed to map to Cedar later | [ADR-0007](adr/0007-policy-format.md) |
| Tech stack: Python/FastAPI, PostgreSQL, Redis, React | [ADR-0003](adr/0003-tech-stack.md) |

## 4. Enforcement modes (OQ-05)

| Mode | Who executes | Tamper-proof? | Allowed risk |
|---|---|---|---|
| **gateway** (default) | Reinly gateway, with its own credentials | Yes, if the deployment follows ADR-0005 | All categories |
| **advisory** | The agent's own code, after Reinly says "allow" | **No.** The agent could skip the check. Shown as "advisory" on the dashboard. | Per agent: `max_advisory_category` (default MEDIUM; HIGH actions are blocked with `GATEWAY_MODE_REQUIRED`). The default policy pack also requires approval for any write, delete, command or push from an advisory agent. |

Advisory mode exists so teams can adopt Reinly step by step, and for tool types that have no executor yet. Advisory agents still get decisions, approvals, audit logging and the kill switch. They just aren't *enforced* at the resource.

## 5. Trust boundaries

They match `docs/requirements/08-threat-model.md`, section 2:

- **TB1/TB2, agent → API:** everything the agent sends is untrusted. Identity comes only from the authenticated credential, never from request fields.
- **TB3, browser → Admin API:** admin JWT plus RBAC. Agent tokens can never call admin endpoints (different audience and signing key).
- **TB4, API → gateway:** the gateway trusts *only* tokens signed with the control plane's key. It verifies them itself and does not trust the network.
- **TB5, gateway → resources:** only the gateway's network has routes to protected resources. Executors run with least privilege.

## 6. Data stores

| Store | Holds | Notes |
|---|---|---|
| PostgreSQL, `reinly` schema | Agents, users, roles, policies, actions, decisions, approvals, executions, audit log, kill switch, costs | The application DB role cannot UPDATE or DELETE audit tables |
| PostgreSQL, `gateway` schema | Encrypted credentials, consumed token IDs | Only the gateway's DB role can access it. It can be a separate database in production. |
| Redis | Kill-switch state (fast path), policy and risk config cache, agent rate counters, event streams, approval waiters | Never the source of truth. If Redis is down, decisions fail closed (see `04-failure-modes.md`) |

## 7. How the documents fit together

```mermaid
flowchart TB
    SA["01 System architecture"] --> LC["02 Request lifecycle"]
    SA --> SAP["03 Sync vs async paths"]
    SA --> FM["04 Failure modes"]
    SA --> MI["05 Multi-agent identity"]
    LC --> ACT["06 Canonical action + action.schema.json"]
    LC --> RM["07 Risk model + default-weights.yaml"]
    LC --> PL["08 Policy language + policy.schema.json"]
    LC --> EV["09 Live events"]
    LC --> AI["10 Audit integrity"]
    LC --> ER["11 Errors and exceptions"]
    ACT --> API["api/openapi.yaml"]
    ER --> API
    EV --> API
    ACT --> DB["database/schema.sql"]
    AI --> DB
```
