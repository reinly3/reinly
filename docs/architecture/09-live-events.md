# 2.2.6 — Live Event Contracts (SSE)

Status: DRAFT for design review (M1).

- Event schema: [`schemas/events.schema.json`](schemas/events.schema.json)
- Examples, validated in CI: [`schemas/examples/events.json`](schemas/examples/events.json)

## 1. Why Server-Sent Events

The dashboard and SDKs only need **server → client** pushes. SSE is plain HTTP, so it works through proxies and load balancers, has built-in reconnect and resume (`Last-Event-ID`), and is simpler to secure and scale than WebSockets. Actions from the dashboard (approve, suspend) are ordinary REST calls. Schedule 2.2.6 mentions "WebSocket/SSE"; this design chooses SSE only.

## 2. Streams

| Endpoint | Who | Content |
|---|---|---|
| `GET /v1/events/stream` | Dashboard users (any role) | Tenant feed: all event types below. Optional filters: `?types=action.*,approval.*&agent_id=…` |
| `GET /v1/agents/me/control-stream` | An agent (agent token) | Only events about **itself**: `agent.status_changed`, `killswitch.changed`, plus `approval.decided` and `action.completed` for its own actions |

Backing store: Redis Streams `tenant:{id}:feed` and `agent:{id}:control`, filled by the outbox relay (03-sync-async-paths.md). Retention is `MAXLEN ~ 100000` per tenant feed and 1,000 per agent control stream, and at least 24 h.

## 3. Wire format

```
id: 1734412345678-0
event: approval.requested
data: {"id":"1734412345678-0","type":"approval.requested","occurred_at":"2026-12-17T06:30:00.123Z","tenant_id":"ten_…","data":{…}}

: keep-alive
```

- `id` = Redis Stream entry ID (monotonic per stream).
- `event` = event type, so browsers can use `addEventListener('approval.requested', …)`.
- `data` = the full JSON envelope (`events.schema.json`), on one line.
- A comment line (`: keep-alive`) every **15 s** keeps proxies from closing idle connections.
- `retry: 3000` is sent on connect (the client reconnects after 3 s).

## 4. Resume and gaps

- Clients reconnect with `Last-Event-ID`. The server continues from the next entry.
- If that ID has already been trimmed, the server sends `resync.required` (`last_event_id_too_old`), and the client reloads its views through REST (`GET /v1/actions`, `/v1/approvals`, `/v1/metrics/overview`) before continuing live.
- Delivery is **at least once**. Clients deduplicate by `id`. Ordering is guaranteed within one stream.

## 5. Event types

| Type | When | Main fields |
|---|---|---|
| `action.proposed` | Action logged | action_id, agent, type, resource, enforcement mode |
| `action.decided` | Decision persisted | outcome, category, score, reason_code, status, top 3 rule IDs |
| `action.status_changed` | Any later transition | from, to, reason_code |
| `action.completed` | Terminal state reached | status, reason_code, duration, result source |
| `approval.requested` | Approval created | approval_id, category, flagged, required approvals, expires_at |
| `approval.decided` | Each vote | vote, decided_by, resulting approval status |
| `approval.expired` | TTL passed | approval_id |
| `agent.registered` | New agent | agent_id, name, parent |
| `agent.status_changed` | Suspend/resume/deactivate (including cascades) | status, reason, changed_by, cascade_from |
| `killswitch.changed` | Global or agent switch changed | scope, engaged, reason, changed_by |
| `policy.changed` | New policy set version | version, changed_by, documents changed |
| `metrics.tick` | Every 10 s | the overview card counters |
| `resync.required` | Resume impossible | reason |

**Privacy rule:** events never contain action parameters, file contents, SQL text, commands or the agent's reasoning, only IDs, types, resource strings and outcomes. The dashboard fetches details over REST, where role checks and redaction apply. This keeps the high-volume event pipeline free of sensitive data.

## 6. Authentication and authorisation

- Dashboard: the admin access token in the `Authorization` header (fetch-based SSE client, 13.1.6). Tokens are never put in query strings.
- When the access token expires during a stream, the server closes it with a final `event: auth.expired`. The client refreshes and reconnects with `Last-Event-ID`.
- Agent control stream: the agent token. Its subject can only read its own control stream.

## 7. Scale

Each API replica keeps one Redis `XREAD BLOCK` loop per stream it serves and fans out to connected clients in memory. The expected load is tens of dashboard connections and one control connection per active agent, well within one replica's capacity. Agents that don't hold a control stream fall back to polling `GET /v1/agents/me` every 5 s (11.9).
