# 20. Kill switch (Phase 11)

How US-KILL-01..03 and `02-request-lifecycle.md` §4.5 are implemented. Code: `backend/src/reinly_server/killswitch/`, plus checks in the action service, the decision engine and the gateway.

## 1. API (11.13)

| Endpoint | Roles | Body | Effect |
|---|---|---|---|
| `GET /v1/kill-switch` | all admin roles | — | Global state (engaged, reason, who, when) and suspended agents, with `cascade_from` |
| `POST /v1/agents/{id}/suspend` | superadmin | `{reason}` | Suspends the agent **and its active descendants** |
| `POST /v1/agents/{id}/resume` | superadmin | `{reason}` | Resumes that agent only. Descendants suspended with it stay suspended. Refused while its parent is stopped. `409` if it isn't suspended |
| `POST /v1/kill-switch/global/engage` | superadmin | `{reason, confirmation: "STOP ALL AGENTS"}` | Stops every agent of the tenant. `422` without a reason or the exact phrase, `409` if already engaged |
| `POST /v1/kill-switch/global/release` | superadmin | `{reason}` | Releases the global stop. Individually suspended agents stay suspended |
| `DELETE /v1/agents/{id}` | superadmin | `{reason}` | Deactivate. Has the same invalidation and cancellation as suspend |
| `GET /v1/agents/me` | the agent | — | `status` and `global_kill_switch_engaged`: the SDK's polling fallback |
| `GET /v1/agents/me/control-stream` | the agent (even if suspended) | `Last-Event-ID` | SSE push: `agent.status_changed`, `killswitch.changed`, `approval.decided`, `action.completed` |

The dashboard asks for a second confirmation click before sending the global stop. The API enforces the typed phrase and the reason (US-KILL-02 AC1).

Errors seen by agents:
- `403 AGENT_SUSPENDED` / `AGENT_DEACTIVATED` when the agent is stopped;
- `403 KILL_SWITCH_ACTIVE` when the global stop is engaged.

The attempt is still logged: the action is stored as `blocked` and its `action_id` is in the error.

## 2. State (11.1)

- **One agent:** `agents.status` is authoritative and re-read on every request. Each suspend and resume also adds a history row to `kill_switch_state`.
- **Global (per tenant):** the latest `kill_switch_state` row with `agent_id IS NULL`.
  - Redis `kill:global:{tenant}` caches it for 30 s.
  - Engaging writes the cache before *and* after the commit. Releasing clears it after the commit.
  - Readers that fill a cache miss use `SET NX`, so a read racing a stop can't overwrite it.
  - On any Redis error the database decides. If the database can't answer either, the request fails, which means deny.

## 3. Where it is enforced (11.4, 11.5, 11.6)

1. **Proposal:** after the action is logged, the agent's status and the global stop are checked (`AGENT_SUSPENDED` / `KILL_SWITCH_ACTIVE`).
2. **Decision engine:** row 1 of the table. A global stop denies everything as `KILL_SWITCH_ACTIVE`, even an allowed LOW action.
3. **Before execution:** `execute` and auto-execute check the global stop again. The approval checks already re-check the agent.
4. **Gateway:** before running, it checks the agent's status and the tenant's global stop in the database, independently of the API.

## 4. What stopping does (11.7, 11.8)

In the same transaction as the stop:
- pending approvals → `rejected`, and their actions → `rejected` (`AGENT_SUSPENDED` / `KILL_SWITCH_ACTIVE`);
- approved but not executed → approval `cancelled`, action `cancelled` (`CANCELLED_BY_KILL_SWITCH`);
- unexpired execution tokens of the affected actions → revoked. The gateway refuses revoked tokens.
- Audit entries: `agent.suspended` / `killswitch.engaged` / `killswitch.released`, with who and why (11.10). History rows go to `kill_switch_state`.

After the commit, the API sends the gateway a **signed cancel request** (`POST /internal/v1/cancel`, an Ed25519 control token with its own audience, valid 30 s). The gateway cancels matching running executions:
- terminal: kills the process group, or the container;
- database: asyncpg cancels the query;
- HTTP: closes the connection;
- git: kills the process.

The execution reports `cancelled`, and the action ends `cancelled` (`CANCELLED_BY_KILL_SWITCH`). File operations are short and run to completion. Cancelling is best effort: if the gateway can't be reached, the stop still holds through token revocation and the gateway's own check.

## 5. Push to SDKs (11.9)

`killswitch.changed` goes to the tenant feed and to every affected agent's control stream. A global stop sends it to each active agent, alongside `agent.status_changed`. The outbox relay publishes these within `REINLY_OUTBOX_RELAY_INTERVAL_MS` (200 ms).

The control stream is SSE with `Last-Event-ID` resume, keepalives (`REINLY_CONTROL_STREAM_BLOCK_MS`) and a maximum connection time (`REINLY_CONTROL_STREAM_MAX_S`, default 15 min). The SDK should also poll `GET /v1/agents/me` every 5 s. The SDK's client code arrives with the SDK phase; the server side is ready.

## 6. Time to effect (11.12)

Target: under 2 s (NFR-08). Enforcement doesn't depend on the push: the very next API request after the stop's commit is refused, because the status and the global stop are read per request.

The integration tests measure:
- suspend → next proposal refused;
- global stop → every agent refused;
- suspend → relay → event received on the control stream.

Each must happen in under 2 s, and the tests fail otherwise. In practice it's the duration of the stop request itself plus one relay interval for the push.

## 7. Known limits

- The SSE stream keeps one blocking Redis read per connected agent. That's fine for MVP scale; a shared reader is a later optimisation.
- A gateway restart loses its list of running executions. Those executions end with the process anyway.
