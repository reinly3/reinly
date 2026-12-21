# 23. Analytics, alerts and weekly reports (Phase 16)

Status: beta (16.1–16.12). Code: `backend/src/reinly_server/analytics/`, migration 0012, dashboard **Risk monitoring**, **Insights** and **Alerts** pages, and "Load more" on **Live activity**.

## 1. What it does

It turns the decisions, approvals and usage Reinly already records into answers: how risky agent activity has been, who and what is involved, what was blocked and why, whether an agent is acting unusually, how reviewers respond, which policy rules do the work, and where the risk weights may need a look. Alert rules turn thresholds on these numbers into notifications, and a weekly summary goes to the notification webhook.

It is **not on the decision path.** Everything here reads what has already been decided. No analytics answer, alert, anomaly or suggestion changes an action's outcome, and the tuning suggestions are never applied automatically. So the fail-closed rule (CLAUDE.md) doesn't apply here. An alert rule that fails to evaluate is logged and skipped; the next pass retries it, and the other rules still run.

## 2. API

All analytics reads are open to every admin role (super admin, approver, auditor) and scoped to the caller's tenant. Only a super admin can change alert rules. Ranges are whole **UTC days**: `from` and `to` are inclusive dates. The default is the last 30 days and the maximum is 366.

| Endpoint | Task | What it returns |
|---|---|---|
| `GET /v1/analytics/risk` | 16.1 | Per day: counts per category, total and average score, for every day in the range including empty ones. Per agent: the same plus the maximum score. Optional `agent_id` |
| `GET /v1/analytics/top-risks` | 16.2 | Agents and targets (`resource`) with the most HIGH + PROHIBITED actions, with average score. Only entries with at least one risky action are listed |
| `GET /v1/analytics/blocked` | 16.3 | Blocked actions by reason code, by enforcing deny rule (audit-mode matches block nothing, so they're not counted) and by agent, plus flagged approvals by status. The explorer itself is the existing `GET /v1/actions?status=blocked` list, linked from the dashboard |
| `GET /v1/analytics/anomalies` | 16.4 | Agents whose rate or risk in the last window is far above their own baseline (§4) |
| `GET /v1/analytics/approvals` | 16.7 | Volumes by status, approve rate, p50/p90/mean response minutes, and breakdowns by category and by reviewer |
| `GET /v1/analytics/policies` | 16.8 | Match counts per policy rule (from `decisions.matched_rules`) and the rules in the current policy set that never matched |
| `GET /v1/analytics/risk-tuning` | 16.9 | Suggestions with the evidence behind them (§5) |
| `GET /v1/analytics/reports/weekly` | 16.6 | One ISO week as JSON, or as Markdown with `format=markdown`. The default is last week |
| `GET/POST /v1/alert-rules`, `PATCH/DELETE /v1/alert-rules/{id}`, `GET /v1/alert-events` | 16.5 | Alert rules and fired alerts (§6) |

Response time counts approved and rejected approvals only. An expired approval had no response, so it isn't counted. "Approved" includes `consumed` (approved and then executed).

## 3. Performance (16.10, 16.11)

- **Rollup.** `reinly.analytics_risk_daily` is a materialized view of decisions per tenant, agent, UTC day and category, with counts, score sum and maximum. A worker refreshes it with `REFRESH MATERIALIZED VIEW CONCURRENTLY` every `REINLY_ANALYTICS_REFRESH_INTERVAL_MS` (default 5 minutes), so readers are never blocked. `analytics_refresh` records when it last ran, and the API returns that time as `rollup_refreshed_at`.
- **Risk over time** reads the rollup for days before today and raw decisions for today only, so the chart never scans more than one day of raw rows. Nothing is counted twice, and today is always current. The weekly report counts its week from raw decisions (`live=True`), so it is exact even if the rollup is a few minutes old.
- **Indexes** (migration 0012): `decisions (tenant_id, decided_at)` and `approvals (tenant_id, created_at)` serve every time-range query. The existing `actions (tenant_id, received_at)` covers the action counts.
- **Cache.** Each API process keeps answers for up to 30 seconds (a small LRU keyed by tenant and parameters), so a dashboard full of admins doesn't repeat the same aggregation. Numbers can therefore lag by up to 30 seconds.
- **Dashboard.** Live activity loads 50 rows at a time with the list cursor ("Load more") instead of 100 at once, and rows are memoised so a live update re-renders only new rows. Analytics queries keep the previous result on screen while a new range loads.

**Deployment note:** refreshing a materialized view requires its owner. Today the API and migrations use the same database role, so this works. If they are ever split (a migration role and a less privileged `reinly_app`), the refresh must run as the owner. Otherwise past days stop updating, the refresh failure is logged, and today stays live.

## 4. Anomaly detection (16.4)

For each agent with activity in the window (default 60 minutes), its actions in the window are compared with its own baseline over the previous `baseline_days` (default 7):

- **Rate spike:** at least 10 actions, at least 3 × the mean per window, and at least mean + 4√mean (about 4 standard deviations for counts, treated as Poisson). An agent with no baseline is flagged only at 30 or more actions in the window, so a new agent isn't an anomaly just for starting.
- **Risk jump:** the window's average score is at least 20 points above the baseline average, with at least 5 actions in the window and 20 in the baseline.

These are deliberately conservative heuristics, chosen to keep false alarms rare. They are shown on the Risk page, and they can drive an alert rule (metric `anomalies`).

## 5. Tuning suggestions (16.9)

The evidence is what reviewers decided on approvals for actions where a risk rule fired (`decisions.risk_explanation`):

| Suggestion | When |
|---|---|
| `lower_weight` | At least 20 decided approvals with that rule, and at least 95 % approved. People keep saying yes, so fewer points or an allow rule may fit |
| `raise_weight` | At least 10 decided, and at least 50 % rejected |
| `never_fired` | The rule fired in none of at least 200 decisions. It may be dead weight, or its feature or condition may be wrong |
| `medium_threshold` | At least 50 MEDIUM approvals, and at least 98 % approved. Reviewers may be rubber-stamping |

Suggestions are text for a human. Changing the risk configuration still goes through `PUT /v1/risk/config`, with its validation, versioning and audit trail. An integration test checks that reading suggestions leaves the configuration unchanged.

## 6. Alert rules (16.5)

A rule has a metric, an optional agent scope, a threshold (`> 0`), a window and a cooldown (5 minutes to 7 days each), and an enabled flag. Names are unique per tenant, and a tenant can have at most 100 rules.

| Metric | Value |
|---|---|
| `action_count`, `blocked_count`, `high_risk_count` | Count in the window |
| `avg_risk_score` | Average score in the window (no decisions: nothing to compare, no firing) |
| `pending_approvals`, `oldest_pending_approval_minutes` | Now (the window doesn't apply) |
| `cost_usd` | Priced LLM cost in the window |
| `anomalies` | Number of anomalies (§4), using the rule's window |

A worker evaluates the enabled rules every `REINLY_ALERT_CHECK_INTERVAL_MS` (default 60 s). Rules are locked with `SKIP LOCKED`, so replicas don't double-fire. A rule fires when the value is **at or above** the threshold and it is outside its cooldown. A firing creates an `alert_events` row, a live `alert.fired` event and an `alert.fired` audit entry (actor `system:alerts`). The notifier sends each event once to the notification webhook (`REINLY_APPROVAL_WEBHOOK_URL`), signed like the approval webhook (`X-Reinly-Event: alert.fired`, `X-Reinly-Timestamp`, `X-Reinly-Signature: sha256=…`). A failed delivery is retried on the next pass. Creating, changing and deleting rules is audited (`alert_rule.*`). Deleting a rule deletes its history.

## 7. Weekly report (16.6)

Once an hour a worker checks whether last week's report has gone out for each tenant. If not, it claims the week in `report_runs`, so only one replica sends it. It then builds the report and posts it to the webhook as `report.weekly`, with both JSON and Markdown in the body. If delivery fails, the claim is rolled back and the next pass retries. A tenant with no actions that week is marked done and gets no message. There's no SMTP yet: a mail relay behind the webhook turns the report into email. Admins can also download any past week from the Insights page or the API.

## 8. Tests (16.12)

`tests/integration/test_analytics.py` seeds actions, decisions and approvals with known categories, scores and timestamps, then checks every number exactly. It covers:

- UTC day boundaries, and that the rollup and live paths give identical results;
- top risks, the blocked breakdown, both anomaly kinds and the no-baseline case;
- approval percentiles and policy matches;
- tuning without side effects;
- each alert metric at and around its threshold, cooldown, isolation of a failing rule, signed and retried delivery;
- the weekly report (JSON, Markdown, webhook, sent once);
- roles and tenant isolation.

Unit tests cover the cache, ISO weeks, decimal formatting and Markdown escaping. Dashboard tests (Vitest) cover the chart, pages and "Load more"; Playwright covers the pages end to end, with axe.
