import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { AppRoutes } from "../App";
import { lastUtcDays } from "../components/RangePicker";
import { RiskTrendChart } from "../components/RiskTrendChart";
import { describeRule } from "../pages/Alerts";
import { json, mockFetch, renderWith, signedIn, type Call } from "./harness";

const AGENT = "agt_01JFAKEAGENT00000000000000";
const RULE = "alr_01JFAKERULE000000000000000";
const empty = { items: [], next_cursor: null };
const running = { global_engaged: false, global_reason: null, global_changed_by: null, global_changed_at: null, suspended_agents: [] };
const counts = { LOW: 0, MEDIUM: 0, HIGH: 0, PROHIBITED: 0, actions: 0, avg_score: null };
const risk = {
  from: "2026-12-20", to: "2026-12-21", rollup_refreshed_at: "2026-12-21T10:00:00Z",
  days: [
    { ...counts, date: "2026-12-20", LOW: 5, MEDIUM: 2, HIGH: 1, PROHIBITED: 0, actions: 8, avg_score: 30 },
    { ...counts, date: "2026-12-21", LOW: 3, MEDIUM: 0, HIGH: 0, PROHIBITED: 2, actions: 5, avg_score: 45 },
  ],
  agents: [],
};
const top = {
  agents: [{ agent_id: AGENT, name: "coder", actions: 3, high: 1, prohibited: 2, avg_score: 85, max_score: 100 }],
  targets: [{ resource: "db:prod/users", actions: 3, high: 1, prohibited: 2, avg_score: 85, agents: 1 }],
};
const blocked = {
  blocked: 2, by_reason: [{ reason_code: "POLICY_DENIED", count: 2 }],
  by_rule: [{ policy: "no-prod", rule_id: "deny-prod", count: 2 }], by_agent: [], flagged_approvals: { rejected: 1 },
};
const rule = {
  id: RULE, name: "too many blocks", metric: "blocked_count", agent_id: null, threshold: "5", window_minutes: 60,
  cooldown_minutes: 60, enabled: true, created_by: "usr_x", created_at: "2026-12-21T00:00:00Z",
  updated_at: "2026-12-21T00:00:00Z", last_fired_at: null,
};

function routes(extra: Record<string, (c: Call) => Response> = {}) {
  return mockFetch({
    "GET /v1/metrics/overview": () => json({}),
    "GET /v1/approvals": () => json(empty),
    "GET /v1/actions": () => json(empty),
    "GET /v1/agents": () => json(empty),
    "GET /v1/kill-switch": () => json(running),
    "GET /v1/events/stream": () => new Response(null, { status: 503 }),
    "GET /v1/analytics/risk": () => json(risk),
    "GET /v1/analytics/top-risks": () => json(top),
    "GET /v1/analytics/blocked": () => json(blocked),
    "GET /v1/analytics/anomalies": () => json({ window_minutes: 60, baseline_days: 7, data: [] }),
    "GET /v1/alert-rules": () => json({ data: [rule] }),
    "GET /v1/alert-events": () => json({ data: [] }),
    ...extra,
  });
}

describe("analytics helpers", () => {
  it("uses UTC days for ranges", () => {
    expect(lastUtcDays(7, new Date("2026-12-21T23:30:00Z"))).toEqual({ from: "2026-12-15", to: "2026-12-21" });
  });

  it("describes alert rules in plain words", () => {
    expect(describeRule({ metric: "blocked_count", threshold: "5", window_minutes: 60 })).toBe("Actions blocked over 60 min at or above 5");
    expect(describeRule({ metric: "pending_approvals", threshold: "3", window_minutes: 60 })).toBe("Approvals waiting (now) at or above 3");
  });
});

describe("risk trend chart", () => {
  it("stacks one segment per non-empty category, with a legend and a table view", async () => {
    const { container } = render(<RiskTrendChart days={risk.days} />);
    expect(within(screen.getByRole("list", { name: "Risk categories" })).getAllByRole("listitem")).toHaveLength(4);
    expect(container.querySelectorAll("path.seg")).toHaveLength(5); // 3 + 2 non-zero segments
    expect(screen.getByRole("img", { name: /2026-12-20: 8 actions, 5 low, 2 medium, 1 high, 0 prohibited/ })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show as a table" }));
    const rows = within(screen.getByRole("table")).getAllByRole("row");
    const last = rows[2];
    if (!last) throw new Error("missing row");
    expect(within(last).getAllByRole("cell").map((c) => c.textContent)).toEqual(["2026-12-21", "3", "0", "0", "2", "5"]);
  });

  it("shows a tooltip on focus", async () => {
    render(<RiskTrendChart days={risk.days} />);
    screen.getByRole("img", { name: /2026-12-21/ }).focus();
    expect(await screen.findByRole("status")).toHaveTextContent("5 actions");
  });
});

describe("risk page", () => {
  it("shows totals, top risks and why actions were blocked", async () => {
    const calls = routes();
    renderWith(<AppRoutes />, { path: "/risk" });
    const ledger = await screen.findByLabelText("Totals for the range");
    expect(within(ledger).getByText("8")).toBeInTheDocument(); // LOW: 5 + 3
    expect(await screen.findByRole("link", { name: "coder" })).toHaveAttribute("href", `/agents/${AGENT}`);
    expect(screen.getByRole("link", { name: "db:prod/users" })).toHaveAttribute("href", "/activity?q=db%3Aprod%2Fusers");
    expect(await screen.findByText("deny-prod")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Explore blocked actions" })).toHaveAttribute("href", "/activity?status=blocked");
    await userEvent.click(screen.getByRole("button", { name: "Last 7 days" }));
    await waitFor(() => {
      const last = calls.filter((c) => c.path.startsWith("/v1/analytics/risk?")).at(-1);
      expect(last?.path).toContain(`from=${lastUtcDays(7).from}`);
    });
  });

  it("calls out unusual activity", async () => {
    routes({
      "GET /v1/analytics/anomalies": () =>
        json({ window_minutes: 60, baseline_days: 7, data: [{ agent_id: AGENT, name: "coder", kind: "rate", current: 40, baseline: 1, detail: "40 actions in 60 min, usually 1.0" }] }),
    });
    renderWith(<AppRoutes />, { path: "/risk" });
    const region = await screen.findByRole("region", { name: "Unusual activity" });
    expect(region).toHaveTextContent("busier than usual (40 actions in 60 min, usually 1.0)");
  });
});

describe("alerts page", () => {
  it("lets a super admin create, switch off and delete rules", async () => {
    const calls = routes({
      "POST /v1/alert-rules": () => json({ ...rule, id: "alr_01JFAKERULE000000000000001", name: "slow reviews" }, 201),
      [`PATCH /v1/alert-rules/${RULE}`]: () => json({ ...rule, enabled: false }),
      [`DELETE /v1/alert-rules/${RULE}`]: () => new Response(null, { status: 204 }),
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderWith(<AppRoutes />, { path: "/alerts" });
    expect(await screen.findByText("Actions blocked over 60 min at or above 5")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Name"), "slow reviews");
    await userEvent.selectOptions(screen.getByLabelText("Measure"), "oldest_pending_approval_minutes");
    await userEvent.type(screen.getByLabelText("Fire at or above"), "30");
    await userEvent.click(screen.getByRole("button", { name: "Create rule" }));
    await waitFor(() =>
      expect(calls.find((c) => c.method === "POST")?.body).toEqual({
        name: "slow reviews", metric: "oldest_pending_approval_minutes", threshold: 30, window_minutes: 60,
        cooldown_minutes: 60, enabled: true,
      }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Turn off too many blocks" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ enabled: false }));
    await userEvent.click(screen.getByRole("button", { name: "Delete too many blocks" }));
    await waitFor(() => expect(calls.some((c) => c.method === "DELETE")).toBe(true));
  });

  it("is read-only for an auditor", async () => {
    routes();
    renderWith(<AppRoutes />, { session: signedIn("auditor"), path: "/alerts" });
    expect(await screen.findByText("too many blocks")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Create rule" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Delete/ })).toBeNull();
  });
});

describe("live activity", () => {
  it("loads more with the cursor", async () => {
    const item = (n: number) => ({
      action_id: `act_01JFAKEACT${String(n).padStart(16, "0")}`, agent_id: AGENT, agent_name: "coder", type: "file_read",
      resource: `file:workspace/${n}`, status: "succeeded", reason_code: null, category: "LOW", risk_score: 5,
      session_id: null, approval_status: null, enforcement_mode: "gateway", received_at: "2026-12-21T10:00:00Z", completed_at: null,
    });
    const calls = routes({
      "GET /v1/actions": (c) =>
        c.path.includes("cursor=c1")
          ? json({ items: [item(99)], next_cursor: null })
          : json({ items: Array.from({ length: 50 }, (_, i) => item(i)), next_cursor: "c1" }),
    });
    renderWith(<AppRoutes />, { path: "/activity" });
    await userEvent.click(await screen.findByRole("button", { name: "Load more" }));
    expect(await screen.findByText("file:workspace/99")).toBeInTheDocument();
    expect(calls.some((c) => c.path.includes("cursor=c1") && c.path.includes("limit=50"))).toBe(true);
    expect(screen.getByText("That's everything.")).toBeInTheDocument();
  });
});
