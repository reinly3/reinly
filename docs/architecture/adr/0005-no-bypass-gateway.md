# ADR-0005: No-bypass strategy (gateway-held credentials, network isolation, signed execution tokens)

- **Status:** Proposed
- **Date:** 2026-12-17
- **Deciders:** to be confirmed at M1 design review
- **Schedule task / related:** 2.1.5, 10.1.x, 10.3.x, US-GW-01, US-GW-02, T-01, T-02, T-03, T-06, T-11, R-02, SM-03

## Context

If an agent can reach a protected resource without going through Reinly, governance is only for show (risk R-02, the top technical risk). SDK-based checks run inside the agent's process and can be skipped (see `docs/requirements/07-competitive-review.md`). This is also Reinly's main differentiator, so it has to be designed in from the start.

## Decision

Three layers, all required for "gateway mode":

### Layer 1: Agents never hold real credentials

- Credentials for databases, APIs, git remotes and file roots live **only** in the gateway's credential vault (`gateway.credentials`). They are encrypted at rest with AES-256-GCM under a key-encryption key from the deployment's secret store (envelope encryption).
- An action names a resource by **reference** (`target.connection: "app_db"`, `target.repo: "reinly"`, `parameters.credential_ref: "github"`), never by secret.
- The gateway injects credentials at execution time. They are never returned in results, logs or errors (output scrubbing of known secret values).
- The SDK refuses to start in gateway mode if it detects common credential environment variables (`DATABASE_URL`, `AWS_SECRET_ACCESS_KEY`, `GITHUB_TOKEN`, …) and logs a warning listing them (T-02). This is a guard against mistakes, not a security boundary.

### Layer 2: Network isolation

- Protected resources accept connections **only from the data-plane network** (firewall rules, security groups, `pg_hba.conf`, API allow-lists, branch protection for git).
- Agents run in a network that can reach the Governance API and nothing protected.
- The gateway is not reachable from agents. Only the Governance API's internal network can call it.
- File executor: governed directories are mounted only into the gateway and sandbox containers, not into agent containers.
- The reference deployment (10.3.2) ships Compose and Kubernetes `NetworkPolicy` examples, plus a **bypass self-test**: a script run from the agent network that tries to reach each registered resource directly and must fail.

### Layer 3: Signed, single-use execution tokens

When the decision is to execute (auto-allowed, or approved), the control plane issues an **execution token**: a compact JWS signed with **Ed25519** (`alg: EdDSA`).

| Claim | Meaning |
|---|---|
| `iss` | `reinly-control-plane` |
| `aud` | `reinly-gateway` |
| `kid` (header) | Signing key ID, for rotation |
| `jti` | Random 128-bit token ID; **single use** |
| `sub` | Agent ID |
| `tid` | Tenant ID |
| `act` | Action ID |
| `ah` | Action hash: SHA-256 of the JCS-canonical payload (ADR-0006) |
| `dec` | Decision ID |
| `apr` | Approval ID (if any) |
| `apn` | Approval nonce (if any; ADR-0006) |
| `iat`, `exp` | Issued at, expiry: 60 s after issue for auto-allowed actions; for approved actions 60 s after *execution is requested* (never more than the approval's own expiry) |

The gateway, **independently of the control plane**:

1. Verifies the signature against the control plane's public key set (it holds no signing key).
2. Checks `aud`, `exp` and `tid`.
3. **Consumes `jti` atomically** (`SET NX` in Redis plus an insert into `gateway.consumed_tokens` with a unique constraint). A replay fails (T-11).
4. Loads the stored canonical action by `act`, **recomputes its hash**, and compares it to `ah` (T-12, and tampering in the DB).
5. **Re-checks the kill switch** for the agent and globally (US-KILL-01).
6. **Re-validates the target at execution time**: resolves symlinks and checks allowed roots (T-06).
7. Executes with injected credentials, timeouts and limits, and returns the result. Any failure in steps 1–6 → refuse, log `GATEWAY_REJECTED` with the reason, alert.

The agent never sees the execution token. It goes control plane → gateway over the internal network. The agent only learns the outcome.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **Three layers (chosen)** | Each layer covers a different failure; matches the threat model | Deployment discipline needed (network rules) |
| SDK-only checks (advisory) | Easy to adopt | Bypassable. Kept as an explicit, labelled "advisory" mode. |
| Gateway with shared HMAC secret | Simpler crypto | Control plane and gateway would share a secret; a gateway compromise could mint tokens. Asymmetric keys keep minting in the control plane only. |
| Long-lived capability tokens given to agents | No internal hop | Tokens can leak and be replayed; agent holds authority |

## Consequences

- The bypass test suite (10.3.3) must cover: direct resource access from the agent network, forged tokens (wrong key, `alg: none`, modified claims), expired tokens, replayed tokens, modified stored payloads, and suspended agents.
- Key management: the Ed25519 private key lives only in the Governance API's secret store; the JWKS is served on the internal network. Rotation runs old and new `kid`s side by side for one token lifetime.
- Each new resource type needs an executor before it can be governed in gateway mode. Until then it is advisory only.
- Documentation must be honest: "tamper-proof" holds only when Layers 1 and 2 are deployed. The dashboard shows a per-agent indicator: gateway or advisory, plus the result of the latest bypass self-test.
