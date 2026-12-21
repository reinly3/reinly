import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { AppRoutes } from "../App";
import { fillDays, niceTicks } from "../components/CostChart";
import { formatUsd } from "../lib/format";
import { json, mockFetch, renderWith, signedIn, user, type Call } from "./harness";

const AGENT = "agt_01JFAKEAGENT00000000000000";
const empty = { items: [], next_cursor: null };
const running = { global_engaged: false, global_reason: null, global_changed_by: null, global_changed_at: null, suspended_agents: [] };
const agent = {
  agent_id: AGENT, name: "coder", description: null, owner_user_id: user().user_id, parent_id: null, root_id: AGENT,
  depth: 0, status: "active", status_reason: null, enforcement_mode: "gateway", max_advisory_category: "MEDIUM",
  roles: ["developer"], framework: null, framework_version: null, tags: [], last_action_at: null, created_at: "2026-12-20T10:00:00Z",
};
const today = new Date().toISOString().slice(0, 10);
const summary = {
  from: "2026-11-22T00:00:00Z", to: "2026-12-22T00:00:00Z", time_zone: "UTC",
  total_usd: "12.5000000000", input_tokens: 1200000, output_tokens: 300000, records: 40, unpriced_records: 3,
  by_day: [{ date: today, cost_usd: "12.5000000000", input_tokens: 1200000, output_tokens: 300000 }],
  by_agent: [{ agent_id: AGENT, name: "coder", cost_usd: "12.5000000000", input_tokens: 1200000, output_tokens: 300000, records: 40, unpriced_records: 3 }],
  by_model: [{ provider: "openai", model: "gpt-5.4", cost_usd: "12.5000000000", input_tokens: 1200000, output_tokens: 300000, records: 37, unpriced_records: 0 },
             { provider: "acme", model: "local-1", cost_usd: "0", input_tokens: 1, output_tokens: 1, records: 3, unpriced_records: 3 }],
};
const price = {
  pricing_id: "prc_01JFAKEPRICE000000000000000", provider: "openai", model: "gpt-5.4", input_per_mtok: "2.500000",
  output_per_mtok: "15.000000", effective_from: "2026-12-01T00:00:00Z", change_note: "from the provider page",
  created_by: user().user_id, created_at: "2026-12-01T00:00:00Z", current: true,
};

function routes(extra: Record<string, (c: Call) => Response> = {}) {
  return mockFetch({
    "GET /v1/metrics/overview": () => json({}),
    "GET /v1/approvals": () => json(empty),
    "GET /v1/actions": () => json(empty),
    "GET /v1/agents": () => json({ items: [agent], next_cursor: null }),
    [`GET /v1/agents/${AGENT}`]: () => json(agent),
    [`GET /v1/agents/${AGENT}/keys`]: () => json([]),
    "GET /v1/policies": () => json([]),
    "GET /v1/kill-switch": () => json(running),
    "GET /v1/events/stream": () => new Response(null, { status: 503 }),
    "GET /v1/costs/summary": () => json(summary),
    "GET /v1/costs/pricing": () => json({ items: [price], starter_prices_as_of: "2026-12-21" }),
    ...extra,
  });
}

describe("money and chart helpers", () => {
  it("formats exact decimal strings, keeping small amounts readable", () => {
    expect(formatUsd("12.5000000000")).toBe("$12.50");
    expect(formatUsd("0.0045900000")).toBe("$0.00459");
    expect(formatUsd("0")).toBe("$0.00");
    expect(formatUsd(null)).toBe("—");
  });

  it("picks clean axis ticks", () => {
    expect(niceTicks(12.5)).toEqual([0, 5, 10, 15]);
    expect(niceTicks(0.0042)).toEqual([0, 0.002, 0.004, 0.006]);
    expect(niceTicks(0)).toEqual([0]);
  });

  it("fills days without usage with zero", () => {
    const days = fillDays("2026-12-01", "2026-12-03", [{ date: "2026-12-02", cost_usd: "1.5", input_tokens: 10, output_tokens: 5 }]);
    expect(days).toEqual([
      { date: "2026-12-01", cost: 0, tokens: 0 },
      { date: "2026-12-02", cost: 1.5, tokens: 15 },
      { date: "2026-12-03", cost: 0, tokens: 0 },
    ]);
  });
});

describe("costs page", () => {
  it("shows totals, unpriced records, the chart's table view and breakdowns", async () => {
    const calls = routes();
    renderWith(<AppRoutes />, { path: "/costs" });
    const ledger = await screen.findByLabelText("Totals for the range");
    expect(within(ledger).getByText("$12.50")).toBeInTheDocument();
    expect(within(ledger).getByText("1,200,000")).toBeInTheDocument();
    expect(screen.getByText(/3 usage records have no matching/)).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /Cost per day, 30 days/ })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show as a table" }));
    expect(screen.getByRole("columnheader", { name: "Day" })).toBeVisible();
    expect(screen.getByRole("link", { name: "coder" })).toHaveAttribute("href", `/agents/${AGENT}`);
    expect(screen.getByText("100.0%")).toBeInTheDocument();
    const summaryCall = calls.find((c) => c.path.startsWith("/v1/costs/summary"));
    expect(summaryCall?.path).toMatch(/from=\d{4}-\d{2}-\d{2}&to=\d{4}-\d{2}-\d{2}&tz=/);
  });

  it("lets a super admin add a price and starter prices", async () => {
    const calls = routes({
      "POST /v1/costs/pricing": () => json(price, 201),
      "POST /v1/costs/pricing/starter": () => json({ items: [price], starter_prices_as_of: "2026-12-21" }),
    });
    renderWith(<AppRoutes />, { path: "/costs" });
    await userEvent.type(await screen.findByLabelText("Provider"), "anthropic");
    await userEvent.type(screen.getByLabelText("Model"), "claude-haiku-4-5");
    await userEvent.type(screen.getByLabelText(/Input, \$/), "1");
    const add = screen.getByRole("button", { name: "Add price" });
    expect(add).toBeDisabled(); // output price missing
    await userEvent.type(screen.getByLabelText(/Output, \$/), "5.00");
    await userEvent.click(add);
    await waitFor(() =>
      expect(calls.find((c) => c.method === "POST" && c.path === "/v1/costs/pricing")?.body).toEqual({
        provider: "anthropic", model: "claude-haiku-4-5", input_per_mtok: "1", output_per_mtok: "5.00",
      }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Add starter prices" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/v1/costs/pricing/starter")).toBe(true));
  });

  it("is read-only for approvers, who also can't export", async () => {
    routes();
    renderWith(<AppRoutes />, { session: signedIn("approver"), path: "/costs" });
    expect(await screen.findByLabelText("Totals for the range")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add price" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Export CSV" })).toBeNull();
  });
});

describe("agent budget", () => {
  it("sets a budget with auto-suspend", async () => {
    const budget = {
      agent_id: AGENT, daily_usd: "10.00", monthly_usd: null, alert_percent: 50, auto_suspend: true,
      updated_by: user().user_id, updated_at: "2026-12-21T00:00:00Z", spent_today_usd: "7.5000000000", spent_this_month_usd: "7.5000000000",
    };
    let set = false;
    const calls = routes({
      [`GET /v1/agents/${AGENT}/budget`]: () => (set ? json(budget) : json({ status: 404, code: "NOT_FOUND" }, 404)),
      [`PUT /v1/agents/${AGENT}/budget`]: () => {
        set = true;
        return json(budget);
      },
    });
    renderWith(<AppRoutes />, { path: `/agents/${AGENT}` });
    await userEvent.click(await screen.findByRole("button", { name: "Set a budget" }));
    const save = screen.getByRole("button", { name: "Save budget" });
    expect(save).toBeDisabled(); // needs a limit
    await userEvent.type(screen.getByLabelText(/Daily limit/), "10");
    const alert = screen.getByLabelText(/Alert when/);
    await userEvent.clear(alert);
    await userEvent.type(alert, "50");
    await userEvent.click(screen.getByRole("checkbox", { name: /Suspend the agent/ }));
    await userEvent.click(save);
    await waitFor(() =>
      expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ daily_usd: "10", monthly_usd: null, alert_percent: 50, auto_suspend: true }),
    );
    expect(await screen.findByText("$7.50 of $10.00")).toBeInTheDocument();
    expect(screen.getByRole("meter", { name: "Today (UTC) spent" })).toHaveAttribute("aria-valuenow", "7.5");
  });
});
