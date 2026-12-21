# 22. Cost tracker (Phase 15)

Status: beta (15.1–15.14). Code: `backend/src/reinly_server/costs/`, migration 0011, SDK `reinly.usage` and `reinly.adapters.langchain.UsageCallback`, dashboard **Costs** page and the agent page's **Budget** panel.

## 1. What it does

It records the LLM tokens each agent uses, prices them with an admin-maintained price table, shows spend per day, agent and model, and enforces per-agent budgets with alerts and optional automatic suspension.

It is **not on the decision path.** Usage is reported after the fact; failing to record or price it never changes an action's outcome. The one control, budget auto-suspend, goes through the same agents and kill-switch services as an admin's suspension, so it behaves identically (descendants suspended, approvals invalidated, running gateway work cancelled, history row, live event).

## 2. Where usage comes from

| Source | How | Notes |
|---|---|---|
| SDK (`source = sdk`) | `POST /v1/usage` with up to 500 records. The SDK buffers records (`reinly.usage.record`) and flushes them in batches; the LangChain `UsageCallback` records every LLM call | Agent token required; suspended agents may still report. A batch is all or nothing: a record in the future (more than 10 min of skew) or linked to another agent's action fails the whole batch with 422, and the SDK drops a refused batch instead of retrying it |
| Gateway (`source = gateway`) | After a governed `api_call` succeeds, the API reads the response body. If the host is a known LLM API (`api.openai.com`, `api.anthropic.com`, `generativelanguage.googleapis.com`, `api.mistral.ai`) and the body has `model` and `usage` (OpenAI or Anthropic shape), a usage row is stored, linked to the action | Best effort: a parsing problem is logged and ignored. Only the response's own token counts are used |

## 3. Pricing and cost calculation

- `model_pricing` holds USD per million input and output tokens, per tenant, provider and model, from an `effective_from` time. A price change is a **new row**; history is kept and audited (`pricing.added`).
- **Matching:** same provider; exact model name first, else the longest priced name that is a prefix of the reported one ending at a separator (`-`, `.`, `:`, `@`, `/`, `_`). So `claude-haiku-4-5-20251001` uses `claude-haiku-4-5`, and `gpt-5.40` doesn't match `gpt-5.4`. Names are lower-cased.
- **Which row:** the latest one that started at or before the usage time. Usage from **before a model's first price** uses that first price (backfill), so adding a missing price prices the waiting history; a later change never rewrites the past.
- **Arithmetic:** `Decimal` only, `in × price_in / 1e6 + out × price_out / 1e6`, rounded half-up to **10 decimal places** and stored as `numeric(20,10)`. Rounding each call to micro-dollars would lose up to $0.0000005 per call (about $0.05 per 100,000 calls); at 10 places sums stay exact to the cent. The API returns money as decimal strings.
- **Unpriced usage** (no matching price) is stored with `cost_usd = NULL`, left out of totals and counted as `unpriced_records`. When an admin adds a price, matching unpriced rows are priced in the same transaction.
- **Starter prices:** `POST /v1/costs/pricing/starter` adds a short built-in list of widely used models (as listed on the providers' pricing pages on 2026-12-21, with the source in each row's note) for models that have no price yet. They are never applied automatically. Prices change: admins must check them.

Prompt caching, batch discounts, long-context surcharges and per-request tool fees are **not** modelled: costs are an estimate at standard rates. Reconcile with the provider's invoice for billing.

## 4. Budgets and alerts

- One budget per agent: a **daily** and/or **monthly** limit in USD, an alert threshold (default 80 %), and `auto_suspend`. Periods are **UTC** days and calendar months (there is no tenant time zone yet).
- After every usage report, and every `REINLY_BUDGET_CHECK_INTERVAL_MS` (60 s) for agents with fresh usage (which covers gateway-recorded usage), spend is compared with each limit:
  - at the threshold → a `warning` alert;
  - at or above the limit → an `exceeded` alert and, with `auto_suspend`, the agent and its descendants are suspended with the reason "Automatic budget stop: …". The suspension is recorded as made by the admin who last set the budget (session `system:budget`).
- `budget_alerts` has one row per agent, period, period start and level, so each alert fires **once** (insert … on conflict do nothing). Each new alert is written to the audit log and the live feed (`budget.alert`) and sent once to the notification webhook (`REINLY_APPROVAL_WEBHOOK_URL`, `X-Reinly-Event: budget.alert`, HMAC-signed like approvals). Email goes through that webhook (for example a mail relay) until SMTP support lands.
- Suspension doesn't lift itself when a new period starts: an admin resumes the agent.

## 5. API

| Endpoint | Roles | Purpose |
|---|---|---|
| `POST /v1/usage` | agent | Report usage (202 `{accepted, unpriced}`) |
| `GET /v1/costs/summary?from&to&tz` | any admin | Totals, by day (in `tz`), by agent, by model; at most 366 days |
| `GET /v1/costs/export?from&to&tz` | super admin, auditor | CSV of usage records; cells that look like formulas are prefixed with `'` |
| `GET /v1/costs/pricing` | any admin | Price list with history; `current` marks the row in force |
| `POST /v1/costs/pricing` | super admin | Add a price (reprices unpriced usage) |
| `POST /v1/costs/pricing/starter` | super admin | Add the starter prices |
| `GET/PUT/DELETE /v1/agents/{id}/budget` | read: any admin; change: super admin | Budget with today's and this month's spend |
| `GET /v1/metrics/overview` | any admin | `cost_today_usd` is now filled in (null when nothing was reported today) |

Schemas: `docs/architecture/api/openapi.yaml` (`ModelPrice`, `PriceList`, `CostSummary`, `AgentBudget`, `Usd`).

## 6. Known limits

- No idempotency key on usage records: an SDK retry after a lost response can store a batch twice. The SDK doesn't retry usage posts automatically (one attempt per flush), which keeps this rare.
- Agents report their own token counts (except gateway-observed calls), so a compromised agent can under-report. Budgets are a cost control, not a security boundary.
- Aggregations are computed on request from `llm_usage` with indexes on `(tenant_id, occurred_at)` and `(agent_id, occurred_at)`; daily rollups come with Phase 16 analytics if volume needs them.
