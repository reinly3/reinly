# Secrets handling audit (task 18.5)

- **Date:** 2026-12-22
- **Scope:** the governance API (`reinly_server`), the execution gateway (`reinly_gateway`), the Python and TypeScript SDKs, and the dashboard. It also covers the Phase 17 integrations (OIDC, Slack, SIEM) that reach `main` with #94.
- **Method:**
  - Inventory every secret the platform creates, receives or stores.
  - Check how each one is stored, displayed, logged and rotated.
  - Drive a realistic session and search every place a secret could leak. This search is automated in `backend/tests/integration/test_secrets_hygiene.py`, so it runs in CI from now on.

## 1. Inventory

### 1.1 Secrets the platform stores

| Secret | Where it lives | Protection at rest | Shown again? | Rotation |
|---|---|---|---|---|
| Agent API key (`rk_live_…`) | `agent_api_keys.key_hash` | HMAC-SHA-256 with a pepper derived from `REINLY_SECRET_KEY` (HKDF). Plain key never stored | Once, at creation | Per key, with optional overlap (`test_rotation_with_and_without_overlap`) |
| Admin password | `users.password_hash` | argon2id | Never | User changes it; bootstrap password refused if it is a placeholder |
| Admin refresh token | `user_sessions.refresh_token_hash` | SHA-256 (256-bit random token) | Once, at login | Rotated on every refresh; reuse of a rotated token revokes all the user's sessions; revoked on logout |
| Agent / admin access tokens | Not stored | Signed JWT, 15 min (agent) / ≤ 60 min (admin) | — | Key derived from `REINLY_SECRET_KEY` |
| Execution tokens | `execution_tokens` (jti, hash binding) | Ed25519-signed, single use, bound to the action hash | — | Signing key derived from `REINLY_SECRET_KEY`; `key_id` recorded |
| Audit checkpoint key | Not stored | Ed25519 key derived from `REINLY_SECRET_KEY` | — | As `REINLY_SECRET_KEY` |
| Gateway credentials (DB passwords, API tokens, git keys) | `gateway.credentials` | Envelope encryption: AES-256-GCM per-secret data key, wrapped by the KEK; tenant, kind and name bound as AAD | Never returned by any API | `reinly-vault put` re-encrypts one credential |
| Webhook signing secret | Deployment secret store; DB holds only `secret_ref` | Not in the database | — | Deployment |
| OIDC state, PKCE verifier, nonce, handoff code | Redis, 600 s / 60 s, deleted on first use (GETDEL) | Short-lived, single use | — | n/a |

### 1.2 Secrets the platform only receives as configuration

| Setting | Type |
|---|---|
| `REINLY_SECRET_KEY` | `SecretStr`. Refused in production if it is a placeholder or shorter than required |
| `REINLY_DATABASE_URL`, `REINLY_REDIS_URL` | `SecretStr` (they can contain passwords) |
| `REINLY_BOOTSTRAP_ADMIN_PASSWORD` | `SecretStr`. Placeholder refused |
| `REINLY_METRICS_TOKEN` | `SecretStr` |
| `REINLY_APPROVAL_WEBHOOK_SECRET` | `SecretStr` |
| `REINLY_OIDC_CLIENT_SECRET` | `SecretStr` (#94) |
| `REINLY_SLACK_BOT_TOKEN`, `REINLY_SLACK_SIGNING_SECRET` | `SecretStr` (#94) |
| `REINLY_SIEM_HTTP_SECRET`, `REINLY_SIEM_HTTP_AUTHORIZATION` | `SecretStr` (#94) |
| Gateway `kek` | `SecretStr` |

All of these can come from files in `REINLY_SECRETS_DIR` (Docker or Kubernetes secrets) as well as from the environment. `backend/tests/unit/test_secret_settings.py` fails if anyone adds a setting whose name looks like a secret without typing it `SecretStr`. It also checks that `repr`, `str` and JSON dumps of the settings never contain a secret.

### 1.3 Secrets an agent may put in its own action parameters

An agent can put a header, a connection string or an environment variable into an action's parameters.

- **Audit log and application log:** these values are redacted (`core/redaction.py`, by key and by pattern).
- **`reinly.actions.canonical_action`:** the exact payload is stored unredacted, on purpose. The gateway executes exactly what was approved (ADR-0006), and approvers see the exact payload (T-10).
- **Guidance:** agents should refer to gateway credentials by name, not pass the secret. See finding F-5.

## 2. What the automated audit checks

`test_secrets_do_not_leak_into_storage_logs_or_errors` covers this session:

1. An admin logs in. A login fails with a wrong password.
2. An agent is created and exchanges its key for a token.
3. The agent proposes actions with a bearer token in an HTTP header, a password inside a `postgresql://` URL, and an AWS secret key.
4. A rejected request carries the API key and the agent token as unknown fields.
5. The admin logs out.

After the session it asserts:

- **Database:** no text or JSON column in the `reinly` or `gateway` schemas contains the API key, either token, the admin password or the wrong password. A positive control checks that the scan does find text that *is* stored, such as the e-mail.
- **Audit log:** none of the parameter secrets appear.
- **Application log:** none of the credentials or parameter secrets appear. A positive control checks that the access log was actually captured.
- **Error body:** the 422 response does not echo the key or the token.

## 3. Findings

| ID | Finding | Severity | Status |
|---|---|---|---|
| F-1 | `migrations/env.py` called `fileConfig()` with the default `disable_existing_loggers=True`. When migrations ran in the same process as the app (the whole integration suite does this), **every application logger was switched off**, security warnings included. So no integration test could ever have caught a secret in a log. Production runs migrations in a separate process, so it was not affected. | Medium | **Fixed** in this PR (`disable_existing_loggers=False`). The new hygiene test has a positive control so this can't silently come back. |
| F-2 | One master secret: the API-key pepper, the auth-token, execution-token and audit-checkpoint signing keys are all derived from `REINLY_SECRET_KEY`. Rotating it invalidates every API key and session at once, and audit checkpoints signed with the old key can no longer be verified. There is no key ring that keeps the previous key for verification. | Medium | Open. Proposed follow-up: a `kid`-based key ring (current plus previous key) for signing keys, and a separately configured pepper. Needs an ADR. |
| F-3 | The vault has no KEK rotation. Each row records `kek_id`, but `Vault` unwraps only with the current KEK. Changing the KEK makes every stored credential unreadable until each one is `put` again. | Medium | Open. Proposed follow-up: accept a previous KEK for unwrapping, and a `reinly-vault rewrap` command. |
| F-4 | The API key prefix `rk_live_` is also Stripe's restricted-key prefix. Secret scanners (GitHub, gitleaks) may report a leaked Reinly key as a Stripe key, or the other way round. Our redaction pattern also redacts Stripe keys, which is harmless. | Low | Open (already on the open-questions list). Changing the prefix needs a migration path for issued keys. |
| F-5 | Secrets put in action parameters are stored and shown to approvers in plain text (by design; see §1.3). | Low (documented behaviour) | Open. Proposed: the SDK warns when a parameter looks like a secret, and the docs recommend gateway credential references. |
| F-6 | No secret was found in the database, the audit log, the application log or error bodies during the automated session. | — | Verified; runs in CI from now on. |

## 4. Recommendations for operators

- Keep `REINLY_SECRET_KEY` and the gateway KEK in a secret manager, mount them as files (`REINLY_SECRETS_DIR`), and never put them in images or compose files.
- Give the gateway its own KEK and database role. The API never needs the KEK.
- Until F-2 is done, plan a `REINLY_SECRET_KEY` rotation as a maintenance window: every agent needs a new API key.
- Set `REINLY_METRICS_TOKEN` in any deployment where `/metrics` is reachable beyond the cluster.
