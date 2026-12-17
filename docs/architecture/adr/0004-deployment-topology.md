# ADR-0004: Deployment topology: modular monolith plus a separate gateway

- **Status:** Proposed
- **Date:** 2026-12-17
- **Deciders:** to be confirmed at M1 design review
- **Schedule task / related:** 2.1.2, NFR-01, NFR-09, T-01, T-22, R-01, R-02

## Context

The control plane has about ten logical components (auth, kill switch, intake, logging, policy, risk, decision, approval, token signing, events, admin API). They are called together, in order, on every action, and the whole chain has a p95 budget of 50 ms (NFR-01). The team has three people (R-01).

At the same time, the threat model needs a hard boundary between whatever *decides* and whatever *holds credentials and touches resources* (T-01, T-22). The terminal executor runs untrusted commands and must be isolated even from the gateway.

## Decision

We deploy **three kinds of process**:

1. **Governance API**: one deployable service (a *modular monolith*) containing auth, kill switch, intake, logger, policy, risk, decision, approval, token signer, event publisher, admin API and cost tracker. Modules talk through in-process interfaces with clear boundaries (`reinly_server.<module>`), with no cross-module DB access except through module services. It scales horizontally: it is stateless, and its state lives in PostgreSQL and Redis.
2. **Execution Gateway**: a **separate service** with its own container, network, DB role and secrets. It is reachable only from the Governance API's internal network, and it is the only component with routes to protected resources and access to the credential vault.
3. **Sandbox runners**: short-lived containers launched by the gateway's terminal executor. They have no network by default, a read-only root filesystem, a non-root user and resource limits.

Plus the static **dashboard** (served by any web server or the API), **PostgreSQL** and **Redis**.

```mermaid
flowchart LR
    subgraph public["Public / agent network"]
        SDK["SDK in agent"]
        BR["Browser"]
    end
    subgraph internal["Internal network"]
        API["Governance API<br/>(N replicas)"]
        PG[("PostgreSQL")]
        RD[("Redis")]
    end
    subgraph isolated["Isolated network: data plane"]
        GW["Execution Gateway<br/>(M replicas)"]
        SB["Sandbox runners"]
    end
    RES[("Protected resources")]
    SDK --> API
    BR --> API
    API --> PG
    API --> RD
    API -- "token + action id" --> GW
    GW --> PG
    GW --> RD
    GW --> SB
    GW --> RES
```

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **Modular monolith + separate gateway (chosen)** | One hop for the latency-critical decision chain; simple to run and develop for 3 people; real security boundary where it matters | Monolith must keep module discipline; gateway adds one internal hop for execution |
| Microservices (one per component) | Independent scaling and deploys | 6–8 network hops per decision blows the latency budget; much more ops work; distributed failures make fail-closed harder |
| Single monolith including execution | Simplest | Credentials and untrusted command execution share a process with the decision logic. One bug or RCE breaks the no-bypass promise (T-01, T-22). |

## Consequences

- Code layout: `backend/src/reinly_server/{auth,kill,intake,log,policy,risk,decision,approval,tokens,events,admin,cost}` and a separate package `backend/src/reinly_gateway/` (same repo, separate entry point and image).
- Docker Compose (3.2.2) defines `api`, `gateway`, `postgres`, `redis` and a `sandbox` image; networks `internal` and `dataplane`.
- If the gateway ever needs higher throughput or stronger isolation, it can be rewritten in another language without touching the control plane, because the interface is the token plus the action ID (ADR-0005).
- Module boundaries are enforced by import-linter rules in CI (to be added with the first module, 3.1.5).
