# Rate limits and quotas (task 18.14)

Reinly limits proposals at three levels. Each one answers `429 RATE_LIMITED` with a `Retry-After` header. The SDKs wait and retry, and the governed call is not made in the meantime.

| Limit | Setting (default) | Counts | Protects against |
|---|---|---|---|
| Per client | `REINLY_RATE_LIMIT_PER_MINUTE` (600) | Every request with the same credential, or from the same IP without one | A single misbehaving client |
| Per agent | `REINLY_AGENT_ACTIONS_PER_MINUTE` (600) | Proposals by one agent | One agent flooding the decision engine |
| Per tenant | `REINLY_TENANT_ACTIONS_PER_MINUTE` (6000) | Proposals by all agents of a tenant | One tenant starving the others |
| Pending approvals | `REINLY_AGENT_MAX_PENDING_APPROVALS` (50) | One agent's actions waiting for a human | Approval flooding, where tired approvers start clicking "approve" (threat T-09) |

- **Windows.** Per-minute counters use fixed one-minute windows in Redis, shared by every API replica. `Retry-After` is the time left in the window, or 30 seconds for the pending-approval cap.
- **Fail closed.** If Redis can't be reached, proposals are refused with `503 GOVERNANCE_UNAVAILABLE`. `REINLY_RATE_LIMIT_ON_REDIS_ERROR=allow` exists for local development only and is refused outside local/test.
- **Turning one off.** Set its value to `0`. With `REINLY_RATE_LIMIT_ENABLED=false` the per-minute quotas are off too, and Redis becomes optional; the pending-approval cap is counted in PostgreSQL and still applies.
- **Load tests** need limits above the test's rate. For example, `REINLY_TENANT_ACTIONS_PER_MINUTE=60000` for 500 decisions per second from one tenant.

**What to tune.** Watch `reinly_rate_limited` and the 429 responses on the `proposeAction` route in the metrics. A legitimate agent that keeps hitting its quota needs either a higher limit, or splitting into several agents with their own keys. Per-agent overrides (a different limit for one agent) are not built yet.

Code: `backend/src/reinly_server/actions/quotas.py`. Tests: `backend/tests/integration/test_quotas.py`.
