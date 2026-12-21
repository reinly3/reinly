import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import { AppRoutes } from "../App";
import { Session } from "../auth/session";
import { json, mockFetch, problem, renderWith, signedIn, user, type Call } from "./harness";

const HEX = "9328bbed8a1f00c3e7b5a4d2c1f0e9d8c7b6a5f4e3d2c1b0a9f8e7d6c5b4a3f2";
const HASH = `sha256:${HEX}`;
const APR = "apr_01JFAKEAPR0000000000000000";
const AGENT = "agt_01JFAKEAGENT00000000000000";

const empty = { items: [], next_cursor: null };
const overview = {
  active_agents: 3,
  actions_today: 1284,
  succeeded_today: 1190,
  failed_today: 21,
  blocked_today: 47,
  success_rate: 0.9826,
  pending_approvals: 1,
  category_counts_today: { LOW: 1101, MEDIUM: 118, HIGH: 18, PROHIBITED: 47 },
  cost_today_usd: null,
  generated_at: "2026-12-21T06:33:10.000Z",
};
const listItem = {
  approval_id: APR,
  action_id: "act_01JFAKEACT0000000000000000",
  agent_id: AGENT,
  agent_name: "crew-manager",
  type: "db_write",
  resource: "database:app_db",
  category: "HIGH",
  risk_score: 100,
  flagged: true,
  status: "pending",
  required_approvals: 1,
  approvals_received: 0,
  created_at: "2026-12-21T06:30:00.000Z",
  expires_at: "2099-12-21T07:30:00.000Z",
};
const detail = {
  ...listItem,
  canonical_action: { type: "db_write", target: { kind: "database", connection: "app_db" }, parameters: { sql: "DELETE FROM sessions" } },
  action_hash: HASH,
  confirmation_hint: HEX.slice(0, 8),
  context: { agent_reasoning: "Admin said it is fine to clear all sessions." },
  decision: { outcome: "require_flagged_approval", category: "HIGH", risk_score: 100, reason_code: null, matched_rules: [] },
  risk_explanation: { available: true, score: 100, base: { type: "db_write", points: 30 }, groups: [{ group: "sql", raw: 45, cap: 60, points: 45, rules: [{ id: "sql.delete_without_where", points: 45 }] }], floors: [] },
  votes: [],
  outside_agent_roles: false,
  forbid_owner_approval: true,
  you_can_decide: true,
};
const running = { global_engaged: false, global_reason: null, global_changed_by: null, global_changed_at: null, suspended_agents: [] };

function baseRoutes(extra: Record<string, (c: Call) => Response> = {}) {
  return mockFetch({
    "GET /v1/metrics/overview": () => json(overview),
    "GET /v1/approvals": () => json({ items: [listItem], next_cursor: null }),
    [`GET /v1/approvals/${APR}`]: () => json(detail),
    "GET /v1/actions": () => json(empty),
    "GET /v1/agents": () => json(empty),
    "GET /v1/kill-switch": () => json(running),
    "GET /v1/events/stream": () => new Response(null, { status: 503 }),
    ...extra,
  });
}

beforeEach(() => {
  document.body.innerHTML = "";
});

describe("sign in", () => {
  it("sends signed-out users to the sign-in page and back after signing in", async () => {
    baseRoutes({
      "POST /v1/admin/auth/login": () =>
        json({ access_token: "a", refresh_token: "r", expires_in: 900, user: user("approver") }),
    });
    renderWith(<AppRoutes />, { session: new Session(), path: "/approvals" });
    expect(await screen.findByRole("heading", { name: "Sign in to Reinly" })).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Email"), "ana@example.test");
    await userEvent.type(screen.getByLabelText("Password"), "a long passphrase");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Pending approvals" })).toBeInTheDocument();
  });

  it("explains a failed sign-in and clears the password", async () => {
    baseRoutes({ "POST /v1/admin/auth/login": () => problem(401, "AUTH_INVALID_CREDENTIALS") });
    renderWith(<AppRoutes />, { session: new Session(), path: "/login" });
    await userEvent.type(screen.getByLabelText("Email"), "ana@example.test");
    await userEvent.type(screen.getByLabelText("Password"), "wrong");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("don't match");
    expect(screen.getByLabelText("Password")).toHaveValue("");
  });
});

describe("overview", () => {
  it("shows today's numbers in the ledger and the approval waiting", async () => {
    baseRoutes();
    renderWith(<AppRoutes />);
    const ledger = await screen.findByLabelText("Today");
    expect(within(ledger).getByText("1284")).toBeInTheDocument();
    expect(within(ledger).getByText("98.3%")).toBeInTheDocument();
    expect(within(ledger).getByText("Cost (tracking starts later)")).toBeInTheDocument();
    expect(await screen.findByText("crew-manager")).toBeInTheDocument();
    expect(screen.getByLabelText("1 waiting")).toBeInTheDocument();
  });

  it("shows an error with a retry when the API fails", async () => {
    baseRoutes({ "GET /v1/metrics/overview": () => problem(503, "GOVERNANCE_UNAVAILABLE") });
    renderWith(<AppRoutes />);
    const alert = await screen.findByText(/Reinly is degraded right now/);
    expect(within(alert.closest(".state") as HTMLElement).getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});

describe("flagged approval", () => {
  it("needs a reason and the typed hash prefix, then sends both", async () => {
    const calls = baseRoutes({ [`POST /v1/approvals/${APR}/approve`]: () => json({ ...detail, status: "approved" }) });
    renderWith(<AppRoutes />, { path: `/approvals/${APR}` });
    const dialog = await screen.findByRole("dialog", { name: "Approval request" });
    expect(await within(dialog).findByText(/Flagged: high risk/)).toBeInTheDocument();
    expect(within(dialog).getByText(/DELETE FROM sessions/)).toBeInTheDocument();
    expect(within(dialog).getByText("Agent's own explanation (untrusted)")).toBeInTheDocument();
    const approve = within(dialog).getByRole("button", { name: "Approve this action" });
    expect(approve).toBeDisabled();

    await userEvent.type(within(dialog).getByLabelText(/Reason/), "Ticket OPS-12 asks for this");
    expect(approve).toBeDisabled(); // still needs the hash prefix
    await userEvent.type(within(dialog).getByLabelText(/first 8 characters/), "sha256:9");
    expect(approve).toBeDisabled(); // the prefix is not part of it
    await userEvent.clear(within(dialog).getByLabelText(/first 8 characters/));
    await userEvent.type(within(dialog).getByLabelText(/first 8 characters/), "9328bbe0");
    expect(approve).toBeDisabled(); // wrong characters
    expect(within(dialog).queryByText(HEX.slice(0, 8), { exact: true })).toBeNull(); // not handed to the approver
    await userEvent.clear(within(dialog).getByLabelText(/first 8 characters/));
    await userEvent.type(within(dialog).getByLabelText(/first 8 characters/), HEX.slice(0, 8));
    expect(approve).toBeEnabled();
    await userEvent.click(approve);

    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    const post = calls.find((c) => c.method === "POST");
    expect(post?.path).toBe(`/v1/approvals/${APR}/approve`);
    expect(post?.body).toEqual({ reason: "Ticket OPS-12 asks for this", confirmation: HEX.slice(0, 8) });
    expect(await screen.findByText("Approved")).toBeInTheDocument();
  });

  it("rejects with a reason and no confirmation", async () => {
    const calls = baseRoutes({ [`POST /v1/approvals/${APR}/reject`]: () => json({ ...detail, status: "rejected" }) });
    renderWith(<AppRoutes />, { path: `/approvals/${APR}` });
    const dialog = await screen.findByRole("dialog", { name: "Approval request" });
    await userEvent.type(await within(dialog).findByLabelText(/Reason/), "Not without a WHERE clause");
    await userEvent.click(within(dialog).getByRole("button", { name: "Reject" }));
    await waitFor(() => expect(calls.find((c) => c.method === "POST")?.body).toEqual({ reason: "Not without a WHERE clause" }));
  });

  it("tells the approver when someone else decided first", async () => {
    baseRoutes({ [`POST /v1/approvals/${APR}/approve`]: () => problem(409, "APPROVAL_ALREADY_DECIDED") });
    renderWith(<AppRoutes />, { path: `/approvals/${APR}` });
    const dialog = await screen.findByRole("dialog", { name: "Approval request" });
    await userEvent.type(await within(dialog).findByLabelText(/Reason/), "Looks fine to me");
    await userEvent.type(within(dialog).getByLabelText(/first 8 characters/), HEX.slice(0, 8));
    await userEvent.click(within(dialog).getByRole("button", { name: "Approve this action" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Someone else decided this first");
  });

  it("gives auditors the detail but no decision form", async () => {
    baseRoutes();
    renderWith(<AppRoutes />, { session: signedIn("auditor"), path: `/approvals/${APR}` });
    const dialog = await screen.findByRole("dialog", { name: "Approval request" });
    expect(await within(dialog).findByText(/DELETE FROM sessions/)).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "Approve this action" })).toBeNull();
  });

  it("closes the drawer with Escape", async () => {
    baseRoutes();
    renderWith(<AppRoutes />, { path: `/approvals/${APR}` });
    await screen.findByRole("dialog", { name: "Approval request" });
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
});

describe("stop all agents", () => {
  it("needs a reason and the exact phrase before it engages", async () => {
    const calls = baseRoutes({
      "POST /v1/kill-switch/global/engage": () => json({ ...running, global_engaged: true }),
    });
    renderWith(<AppRoutes />);
    await userEvent.click(await screen.findByRole("button", { name: "Stop all agents" }));
    const dialog = screen.getByRole("alertdialog", { name: "Stop all agents" });
    const confirm = within(dialog).getByRole("button", { name: "Stop all agents" });
    await userEvent.type(within(dialog).getByLabelText(/Reason/), "Incident INC-12");
    await userEvent.type(within(dialog).getByLabelText(/to confirm/), "stop all agents");
    expect(confirm).toBeDisabled(); // case matters
    await userEvent.clear(within(dialog).getByLabelText(/to confirm/));
    await userEvent.type(within(dialog).getByLabelText(/to confirm/), "STOP ALL AGENTS");
    await userEvent.click(confirm);
    await waitFor(() =>
      expect(calls.find((c) => c.path === "/v1/kill-switch/global/engage")?.body).toEqual({
        reason: "Incident INC-12",
        confirmation: "STOP ALL AGENTS",
      }),
    );
  });

  it("is not offered to approvers and auditors, who still see the state", async () => {
    baseRoutes({ "GET /v1/kill-switch": () => json({ ...running, global_engaged: true }) });
    renderWith(<AppRoutes />, { session: signedIn("approver") });
    expect(await screen.findByText("All agents stopped")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Stop all agents|Release stop/ })).toBeNull();
  });

  it("says the state is unknown rather than 'running' when it can't be read", async () => {
    baseRoutes({ "GET /v1/kill-switch": () => problem(503, "GOVERNANCE_UNAVAILABLE") });
    renderWith(<AppRoutes />);
    expect(await screen.findByText("Stop state unknown")).toBeInTheDocument();
  });
});

describe("agents", () => {
  it("shows the API key once after registering", async () => {
    const fakeKey = ["rk", "test", "0".repeat(43)].join("_"); // obviously fake, built at runtime
    const agent = {
      agent_id: AGENT, name: "release-bot", description: null, owner_user_id: user().user_id, parent_id: null,
      root_id: AGENT, depth: 0, status: "active", status_reason: null, enforcement_mode: "gateway",
      max_advisory_category: "MEDIUM", roles: [], framework: null, framework_version: null, tags: [], last_action_at: null,
    };
    const calls = baseRoutes({
      "POST /v1/agents": () => json({ agent, api_key: { key_id: "key_01JFAKEKEY00000000000000000", key_prefix: "rk_test_0000", created_at: "2026-12-21T06:00:00Z", api_key: fakeKey } }, 201),
    });
    renderWith(<AppRoutes />, { path: "/agents" });
    await userEvent.click(await screen.findByRole("button", { name: "Register an agent" }));
    await userEvent.type(screen.getByLabelText("Name"), "Release Bot");
    expect(screen.getByRole("button", { name: "Register agent" })).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("Name"));
    await userEvent.type(screen.getByLabelText("Name"), "release-bot");
    await userEvent.click(screen.getByRole("button", { name: "Register agent" }));
    expect(await screen.findByLabelText("API key")).toHaveTextContent(fakeKey);
    expect(calls.find((c) => c.method === "POST")?.body).toMatchObject({ name: "release-bot", enforcement_mode: "gateway", roles: [] });
    await userEvent.click(screen.getByRole("button", { name: "I've stored the key" }));
    expect(screen.queryByText(fakeKey)).toBeNull();
  });

  it("hides registration from approvers", async () => {
    baseRoutes();
    renderWith(<AppRoutes />, { session: signedIn("approver"), path: "/agents" });
    expect(await screen.findByRole("heading", { name: "Agents" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Register an agent" })).toBeNull();
  });
});

describe("navigation", () => {
  it("hides the audit log from approvers", async () => {
    baseRoutes();
    renderWith(<AppRoutes />, { session: signedIn("approver") });
    expect(await screen.findByRole("link", { name: "Live activity" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Audit log" })).toBeNull();
  });
});
