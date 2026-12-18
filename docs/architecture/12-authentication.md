# 12 — Authentication and the agent registry (Phase 4)

Status: implemented in Phase 4 (tasks 4.1.x and 4.2.x). This document is the usage guide for the authentication API (task 4.2.10). The contract is [api/openapi.yaml](api/openapi.yaml), tags `agent-auth`, `admin-auth` and `agents`.

## 1. Two kinds of caller

| Caller | Credential | Sent as | Audience (`aud`) | Lifetime |
|---|---|---|---|---|
| Agent | API key `rk_live_…` (51 characters) | only to `POST /v1/auth/token` | — | until revoked or `expires_at` |
| Agent | agent token (JWT, EdDSA) | `Authorization: Bearer …` on agent endpoints | `reinly-agent-api` | 15 min (`REINLY_AGENT_TOKEN_TTL_S`, max 900) |
| Dashboard user | e-mail + password | only to `POST /v1/admin/auth/login` | — | — |
| Dashboard user | access token (JWT, EdDSA) | `Authorization: Bearer …` on admin endpoints | `reinly-admin-api` | 15 min (`REINLY_ADMIN_ACCESS_TOKEN_TTL_S`) |
| Dashboard user | refresh token (random, opaque) | only to `POST /v1/admin/auth/refresh` | — | 7 days absolute (`REINLY_ADMIN_REFRESH_TOKEN_TTL_S`) |

An agent token is never accepted on an admin endpoint, and an admin token never on an agent endpoint: the audiences differ.

## 2. Agents

### Register (SuperAdmin)

```bash
curl -s -X POST http://127.0.0.1:8000/v1/agents \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "coder", "framework": "langchain", "description": "Coding agent", "tags": ["team-a"]}'
```

The response contains `agent` and `api_key`. **`api_key.api_key` is shown once.** Only an HMAC of it is stored, so nobody can show it again; if it is lost, create a new key.

* `name`: lowercase letters, digits, `-` and `_`, unique in the tenant.
* `owner_user_id`: defaults to the caller; must be an active user. The owner can't approve the agent's actions later (no self-approval).
* `parent_id`: makes the agent a child in an agent team (see [05-multi-agent-identity.md](05-multi-agent-identity.md)). The parent must be active. Teams are at most three levels deep.
* `roles`: refused (422) until role assignment ships with the policy engine in Phase 6. Nothing is silently ignored.

### Get a token and call as the agent

```bash
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/v1/auth/token \
  -H "Authorization: Bearer $REINLY_API_KEY" | jq -r .access_token)
curl -s http://127.0.0.1:8000/v1/agents/me -H "Authorization: Bearer $TOKEN"
```

The SDK does this for you and renews the token before it expires.

**Every request re-checks the database.** A token is only accepted if its key is still valid and the agent is still `active`. So revoking a key or suspending an agent works on the next request (US-AUTH-03 AC1: "within 5 seconds"), not when the token expires.

### Keys: rotate and revoke

| Goal | Call |
|---|---|
| Add a key, keep the old ones | `POST /v1/agents/{id}/keys` |
| Rotate with an overlap (deploy the new key, then the old one stops) | `POST /v1/agents/{id}/keys` with `{"revoke_existing_after_seconds": 3600}` |
| Rotate immediately | `POST /v1/agents/{id}/keys` with `{"revoke_existing_after_seconds": 0}` |
| Key that expires by itself | `{"expires_at": "2027-03-31T00:00:00Z"}` |
| Revoke one key now (leaked) | `DELETE /v1/agents/{id}/keys/{key_id}` |
| See keys (prefix and dates only) | `GET /v1/agents/{id}/keys` (SuperAdmin, Auditor) |

### Status

| Status | Meaning | How |
|---|---|---|
| `active` | Can authenticate and act | default |
| `suspended` | Refused with `403 AGENT_SUSPENDED`; reversible | kill switch, Phase 11 (`/suspend`, `/resume`); also set on descendants of a suspended or deactivated agent |
| `deactivated` | Refused with `403 AGENT_DEACTIVATED`; final; all keys revoked | `DELETE /v1/agents/{id}` with `{"reason": "…"}` |

Agents are never deleted, so their history stays complete. Suspending or deactivating an agent suspends its active descendants. Resuming an agent doesn't resume its descendants, and an agent can't be resumed while its parent is stopped.

## 3. Dashboard users

```bash
curl -s -X POST http://127.0.0.1:8000/v1/admin/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email": "admin@reinly.local", "password": "…"}'
```

* Passwords are hashed with **argon2id**. New passwords need 12-1024 characters.
* Unknown e-mail, wrong password, disabled account and locked account all get the same `401 AUTH_INVALID_CREDENTIALS`, so the API doesn't reveal which accounts exist.
* **Lockout:** after `REINLY_LOGIN_MAX_FAILURES` (5) wrong passwords the account is locked for `REINLY_LOGIN_LOCKOUT_S` (15 min).
* **Rate limit:** `REINLY_LOGIN_ATTEMPTS_PER_MINUTE` (10) login and refresh attempts per client IP, then `429 RATE_LIMITED` with `Retry-After`. If Redis is down, login is refused (fail closed).
* **Refresh** rotates the refresh token: the old one stops working. If a used refresh token comes back (it was copied), **every** session of that user is ended. That is the signal of a stolen token.
* **Logout** ends the session. Its access token stops working on the next request.
* Roles (`superadmin`, `approver`, `auditor`) are read from the database on every request, so a role change or a disabled account takes effect at once.

| Endpoint | Roles |
|---|---|
| `GET /v1/agents`, `GET /v1/agents/{id}` | superadmin, approver, auditor |
| `POST/PATCH/DELETE /v1/agents…`, key create/revoke | superadmin |
| `GET /v1/agents/{id}/keys` | superadmin, auditor |

### Bootstrap procedure (task 4.2.12)

1. Run the migrations, then the seed: `python -m reinly_server.seed` (`make seed`, or the `seed` container in `docker compose --profile app up`).
2. The seed creates the default tenant and one **superadmin**: `REINLY_BOOTSTRAP_ADMIN_EMAIL` (default `admin@reinly.local`).
3. If `REINLY_BOOTSTRAP_ADMIN_PASSWORD` is set (local `.env` only; the placeholder is refused outside local/test), that is the password. Otherwise a random password is generated and **printed once** by the seed. With Docker Compose, read it with `docker compose logs seed`. Store it in the team password manager.
4. Log in, then create one account per person (shared accounts defeat the audit trail):

```bash
python -m reinly_server.auth.cli create-user --email riddhi@example.com --role approver --name "Riddhi"
python -m reinly_server.auth.cli reset-password --email admin@reinly.local    # lost password
```

The CLI prints a random password once. To choose one, pipe it in with `--password-stdin`; passwords are never accepted as command-line arguments. `reset-password` also unlocks the account and ends its sessions. In Docker: `docker compose run --rm api python -m reinly_server.auth.cli …`.

## 4. Keys and secrets on the server

Everything is derived from `REINLY_SECRET_KEY` with HKDF-SHA-256, one label per use:

| Derived key | Used for |
|---|---|
| `agent-api-key-pepper` | HMAC-SHA-256 of agent API keys |
| `auth-token-signing-ed25519` | Ed25519 key that signs agent and admin tokens (`kid` = hash of the public key) |

**Rotating `REINLY_SECRET_KEY` invalidates every API key and every token.** Plan it as an incident procedure: new secret, restart, re-issue agent keys, everyone logs in again. Execution tokens (Phase 10) get a separate key that the gateway can verify.

## 5. Audit events

Written in the same transaction as the change. Failures that concern a known agent or user are committed even though the request fails.

| Event | When |
|---|---|
| `agent.registered`, `agent.updated`, `agent.deactivated`, `agent.suspended`, `agent.resumed` | registry changes (actor: the admin) |
| `agent.key_created`, `agent.key_revoked` | key changes |
| `auth.agent_token_issued`, `auth.agent_key_refused` | token exchange (wrong secret, revoked or expired key, stopped agent) |
| `auth.login_succeeded`, `auth.login_failed`, `auth.login_refused` | dashboard login (refused = locked or disabled) |
| `auth.session_refreshed`, `auth.refresh_reuse_detected`, `auth.logout` | sessions |
| `user.created`, `user.password_reset` | seed and CLI |

Attempts with an unknown key prefix or e-mail have no tenant to attach to. They go to the application log (`reinly.auth`) and the `reinly_auth_failures{kind, reason}` metric instead.

## 6. Known limits

* **Client IP behind a proxy.** The login rate limit uses the client address. Behind Caddy, uvicorn must trust the proxy's `X-Forwarded-For` (`--forwarded-allow-ips`); otherwise every login shares the proxy's address and one bucket. To be configured with the staging deployment.
* **One database read per authenticated request.** Each request reads the key or session and the agent or user. This keeps revocation immediate. A short cache (Redis, invalidated on change) can come later if the latency budget needs it (02-request-lifecycle.md: 2 ms for auth).
* **The key prefix `rk_live_`** is also the prefix of Stripe restricted keys, so secret scanners (GitHub push protection, gitleaks) may report a leaked Reinly key as a Stripe key. Changing the prefix is a design decision for the team.
* `GET /v1/agents/me` reports `global_kill_switch_engaged: false` until the kill switch exists (Phase 11).
