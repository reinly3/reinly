# 19. Execution gateway (Phase 10)

How ADR-0004 (separate gateway) and ADR-0005 (no bypass) are implemented. Code: `backend/src/reinly_gateway/` (the gateway) and `backend/src/reinly_server/tokens/` (the control-plane side).

## 1. Flow

```
agent -> API: propose (or execute after approval)
API:  decision allow / approval consumed
      action -> executing; record + sign execution token (jti, ah, dec, apr, apn); COMMIT
API -> gateway (internal network): POST /internal/v1/execute {action_id, token}
gateway: verify token -> spend jti -> issue record -> stored action + hash -> decision /
         approval (nonce, consumed) -> agent active -> executor re-validates target -> run
gateway -> API: outcome            API: executions row, succeeded / failed, audit, events
```

- **LOW, allowed, gateway mode:** runs in the same request as the proposal (02 §4.1). The response carries the result.
- **After approval:** `POST /v1/actions/{id}/execute` consumes the approval and runs it. With `auto_execute_on_approval`, the approving vote runs it straight away.
- **No gateway configured** (`REINLY_GATEWAY_URL` unset): nothing runs in gateway mode. Allowed actions stay `approved`, and `execute` answers 503 without consuming the approval. This is fail closed.

## 2. Execution tokens (`reinly_server/tokens/execution.py`)

- **Format:** compact JWS, `alg: EdDSA` (Ed25519) only. Claims as in ADR-0005. Lifetime 60 s. `jti` is 128 random bits.
- **Signing key:** derived from `REINLY_SECRET_KEY` with HKDF (label `execution-token-ed25519`). The gateway gets the **public** keys from `GET /internal/v1/jwks` on the API (`REINLY_GATEWAY_JWKS_URL`), or from a static `REINLY_GATEWAY_JWKS`. It can't mint tokens.
- **Issue record:** every token is recorded in `reinly.execution_tokens`, and the gateway requires that record.

## 3. Gateway checks (`reinly_gateway/service.py`)

In order, independently of the control plane:
1. The signature, `kid`, `alg`, issuer, audience and expiry are valid, and every claim is present.
2. The token names the action in the request.
3. The `jti` is spent in `gateway.consumed_tokens` (unique; plus a Redis `SET NX` fast path). This is committed *before* the other checks, so even a refused token can't be retried.
4. The issue record exists, isn't revoked, and matches the action, decision, tenant and approval.
5. The stored action belongs to the token's tenant and agent, is `executing`, and its recomputed JCS hash equals both the stored hash and the token's `ah`.
6. The decision belongs to the action and is `allow`. For approval outcomes: the approval belongs to the action, its nonce equals `apn`, it has the same hash, and it is `consumed`.
7. The agent is `active`. The global kill switch arrives in Phase 11.
8. The executor re-validates the target against the gateway's own configuration.

Any failure → `403 {"code": "GATEWAY_REJECTED", "reason"}`, logged on `reinly.gateway.security`. The control plane then marks the action `failed` (`GATEWAY_REJECTED`) and audits `gateway.rejected`. Missing configuration or credentials → `503 EXECUTOR_UNAVAILABLE`. Each run is journalled in `gateway.execution_journal` before and after it executes.

## 4. Executors (`reinly_gateway/executors/`)

| Executor | Types | Protection |
|---|---|---|
| File | file_read/write/modify/delete | Registered roots only (`REINLY_GATEWAY_FILE_ROOTS`). The path is walked component by component from a root descriptor with `O_NOFOLLOW`/`O_DIRECTORY` (no symlink escapes, even if swapped in mid-operation). `..`, absolute paths and the root itself are refused. Writes are atomic (temp file + rename). Modify applies a **strict** unified diff (no fuzz). Recursive delete uses descriptor-based `rmtree`. |
| Terminal | terminal_exec | Sandbox profiles (`REINLY_GATEWAY_SANDBOXES`). The command is checked again at execution time: no pipe-to-interpreter, obfuscation or sudo/su; deny and allow lists; shell strings only where allowed. The **docker** runner uses no network, a read-only rootfs, `--cap-drop ALL`, `no-new-privileges`, user 65534, and memory/CPU/pids limits. The **local** runner has rlimits and a cleared environment, is not a sandbox, and is refused outside local/test. Timeouts kill the whole process group or container, and output is capped. |
| Database | db_query, db_write | PostgreSQL. The DSN comes from the vault. `db_query` runs in a **read-only transaction**. One prepared statement with bind parameters, `statement_timeout`, and a cursor up to `max_rows` with a truncation flag. |
| HTTP | api_call | The host must be a registered `http` target or in `REINLY_GATEWAY_HTTP_ALLOWED_HOSTS`. Every resolved address must be public (no loopback, private, link-local/metadata). No redirects, a capped body, and agent auth headers stripped. `credential_ref` is injected from the vault and scrubbed from the result. |
| Git | git_commit, git_push | Registered working copies only (`REINLY_GATEWAY_REPOS`). Safe branch, remote and path names. Commits use the gateway's identity, with no hooks. Force pushes to protected branches are refused even if approved; other force pushes use `--force-with-lease`. Credentials go through `GIT_ASKPASS` from the vault. |

New resource types get an executor class with `types` and `execute(context) -> Outcome`. They raise `Refused` (→ GATEWAY_REJECTED) or `Unavailable` (→ EXECUTOR_UNAVAILABLE).

## 5. Credential vault (`reinly_gateway/vault.py`)

`gateway.credentials` uses AES-256-GCM envelope encryption:
- each credential has its own data key, wrapped by the KEK (`REINLY_GATEWAY_KEK`, base64 of 32 bytes, from the deployment secret store);
- tenant, kind and name are bound as associated data;
- secrets never appear in arguments, URLs, results or logs, and known values (and their base64) are scrubbed from outputs.

Add or rotate a credential on the gateway host; the secret is read from stdin:

```
printf '%s' "$DSN" | python -m reinly_gateway.vault put --tenant ten_... --kind database --name app_db
```

## 6. Deployment (10.3.2)

- **Same image, separate process:** `python -m reinly_gateway`, port 8100, no published port. A separate image is a later option (ADR-0004).
- **Local Compose:**
  - The API and gateway share an `internal` network called `control`.
  - The local runner is used, and credentials need `REINLY_GATEWAY_KEK`.
  - The sandbox image is `infra/sandbox/Dockerfile`.
- **Production network rules (layer 2):**
  - agents reach only the Governance API;
  - the gateway is reachable only from the API network;
  - protected resources accept connections only from the gateway's network;
  - the database roles in `schema.sql` keep `reinly_app` away from `gateway.*`.
- **Bypass self-test:** from the agent network, `scripts/bypass_selftest.py postgres:5432 redis:6379 gateway:8100 <each resource>` must report that nothing is reachable.
- **Load test:** `scripts/gateway_load_test.py` (10.3.5). It isn't run in CI, and results should be recorded against staging.

## 7. Known gaps

- **Result unknown:** if the gateway doesn't answer in time after the request was sent, the action stays `executing` (it may have run) and `gateway.result_unknown` is audited. Reconciling from `gateway.execution_journal` is a follow-up.
- **DNS rebinding:** HTTP host checks resolve DNS and then connect separately, so a rebinding window remains. The network rules (layer 2) are the backstop.
- **Kill switch:** the global kill switch, token revocation on suspend, and cancelling in-flight executions are Phase 11.
- **Pen test and M3 review:** penetration testing (10.3.4) and the M3 review (10.3.6) are human tasks.
