import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { AppRoutes } from "../App";
import { notificationFor, showApprovalAlert, titleFor } from "../live/notify";
import { statsFor } from "../pages/AgentDetail";
import { json, mockFetch, problem, renderWith, signedIn, user, type Call } from "./harness";

const AGENT = "agt_01JFAKEAGENT00000000000000";
const POL = "pol_01JFAKEPOL0000000000000000";
const empty = { items: [], next_cursor: null };
const running = { global_engaged: false, global_reason: null, global_changed_by: null, global_changed_at: null, suspended_agents: [] };
const agent = {
  agent_id: AGENT, name: "coder", description: null, owner_user_id: user().user_id, parent_id: null, root_id: AGENT,
  depth: 0, status: "active", status_reason: null, enforcement_mode: "gateway", max_advisory_category: "MEDIUM",
  roles: ["developer"], framework: "langchain", framework_version: "0.3", tags: [], last_action_at: null,
  created_at: "2026-12-20T10:00:00Z",
};
const POLICY_YAML = `apiVersion: reinly.dev/v1
kind: Policy
metadata:
  name: protect-billing
spec:
  priority: 100
  rules:
    - id: approve-billing
      effect: require_approval
      actions:
        - file_write
      match:
        resources:
          - file:workspace:billing/**
`;
const policy = {
  policy_id: POL, kind: "Policy", name: "protect-billing", version: 3, content: {}, source_yaml: POLICY_YAML,
  policy_set_version: 9, updated_by: user().user_id, updated_at: "2026-12-21T06:00:00Z",
};
const role = { ...policy, policy_id: "pol_01JFAKEROLE000000000000000", kind: "Role", name: "developer", source_yaml: "kind: Role\n" };
const ops = { ...role, policy_id: "pol_01JFAKEROLE00000000000000B", name: "ops" };

function action(status: string, category: string | null) {
  return {
    action_id: `act_01JFAKE${Math.random().toString(36).slice(2, 10).toUpperCase().padEnd(19, "0")}`,
    agent_id: AGENT, agent_name: "coder", type: "file_read", resource: "file:workspace:a", status,
    reason_code: null, category, risk_score: 10, approval_status: null, enforcement_mode: "gateway",
    received_at: "2026-12-21T06:00:00Z", completed_at: null,
  };
}

function routes(extra: Record<string, (c: Call) => Response> = {}) {
  return mockFetch({
    "GET /v1/metrics/overview": () => problem(503, "GOVERNANCE_UNAVAILABLE"),
    "GET /v1/approvals": () => json(empty),
    "GET /v1/actions": () => json({ items: [action("succeeded", "LOW"), action("blocked", "PROHIBITED")], next_cursor: null }),
    "GET /v1/agents": () => json({ items: [agent], next_cursor: null }),
    [`GET /v1/agents/${AGENT}`]: () => json(agent),
    [`GET /v1/agents/${AGENT}/keys`]: () =>
      json([{ key_id: "key_01JFAKEKEY00000000000000000", key_prefix: "rk_test_ab12", created_at: "2026-12-20T10:00:00Z", expires_at: null, revoked_at: null, last_used_at: null }]),
    "GET /v1/kill-switch": () => json(running),
    "GET /v1/events/stream": () => new Response(null, { status: 503 }),
    "GET /v1/policies": () => json([policy, role, ops]),
    [`GET /v1/policies/${POL}`]: () => json(policy),
    [`GET /v1/policies/${POL}/versions`]: () =>
      json([
        { version: 3, change_note: "tighten", source_yaml: POLICY_YAML, created_by: user().user_id, created_at: "2026-12-21T06:00:00Z" },
        { version: 2, change_note: "first draft", source_yaml: "kind: Policy # v2\n", created_by: user().user_id, created_at: "2026-12-20T06:00:00Z" },
      ]),
    ...extra,
  });
}

describe("agent detail", () => {
  it("summarises recent actions", () => {
    const s = statsFor([action("succeeded", "LOW"), action("failed", "LOW"), action("blocked", "PROHIBITED"), action("pending_approval", "MEDIUM")] as never);
    expect(s).toMatchObject({ total: 4, succeeded: 1, failed: 1, blocked: 1, waiting: 1, successRate: 0.5 });
    expect(s.categories).toEqual({ LOW: 2, PROHIBITED: 1, MEDIUM: 1 });
  });

  it("shows identity, stats, keys and edits roles", async () => {
    const calls = routes({
      [`PUT /v1/agents/${AGENT}/roles`]: () => json({ agent: { ...agent, roles: ["developer", "ops"] }, warnings: ["ops allows terminal_exec"] }),
    });
    renderWith(<AppRoutes />, { path: `/agents/${AGENT}` });
    expect(await screen.findByRole("heading", { name: "coder" })).toBeInTheDocument();
    expect(await screen.findByText("rk_test_ab12…")).toBeInTheDocument();
    expect(within(screen.getByLabelText("Last 100 actions")).getByText("Recent actions").previousSibling).toHaveTextContent("2");
    await userEvent.click(screen.getByRole("button", { name: "Change roles" }));
    await userEvent.click(await screen.findByRole("checkbox", { name: "ops" }));
    await userEvent.click(screen.getByRole("button", { name: "Save roles" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ roles: ["developer", "ops"] }));
    expect(await screen.findByText("ops allows terminal_exec")).toBeInTheDocument();
  });

  it("hides key and role editing from approvers", async () => {
    routes();
    renderWith(<AppRoutes />, { session: signedIn("approver"), path: `/agents/${AGENT}` });
    expect(await screen.findByRole("heading", { name: "coder" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Change roles" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "API keys" })).toBeNull();
  });
});

describe("policy editor", () => {
  it("edits in the form and saves the next version with If-Match", async () => {
    const calls = routes({ [`PUT /v1/policies/${POL}`]: () => json({ ...policy, version: 4 }) });
    renderWith(<AppRoutes />, { path: `/policies/${POL}` });
    const ttl = await screen.findByLabelText("Expires after (minutes)");
    await userEvent.click(screen.getByRole("checkbox", { name: /Flagged/ }));
    await userEvent.clear(ttl);
    await userEvent.type(ttl, "15");
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();
    const save = screen.getByRole("button", { name: "Save version 4" });
    expect(save).toBeDisabled(); // needs a change note
    await userEvent.type(screen.getByLabelText(/What changed/), "Billing writes are flagged");
    await userEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    const put = calls.find((c) => c.method === "PUT");
    expect(put?.headers.get("If-Match")).toBe('"3"');
    const body = put?.body as { source_yaml: string; change_note: string };
    expect(body.change_note).toBe("Billing writes are flagged");
    expect(body.source_yaml).toContain("flagged: true");
    expect(body.source_yaml).toContain("ttl_minutes: 15");
  });

  it("blocks saving while the form has problems", async () => {
    routes();
    renderWith(<AppRoutes />, { path: `/policies/${POL}` });
    const name = await screen.findByLabelText("Name");
    await userEvent.clear(name);
    await userEvent.type(name, "Bad Name");
    await userEvent.type(screen.getByLabelText(/What changed/), "rename");
    expect(screen.getByText(/Name: lowercase letters/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save version 4" })).toBeDisabled();
  });

  it("checks YAML with the server and shows errors and warnings", async () => {
    const calls = routes({
      "POST /v1/policies/validate": () =>
        json({ valid: false, errors: [{ document: "p", pointer: "/spec/rules/0", message: "effect is required" }], warnings: [{ document: "p", rule_id: "r", code: "BROAD_ALLOW", message: "matches everything" }] }),
    });
    renderWith(<AppRoutes />, { path: `/policies/${POL}` });
    await userEvent.click(await screen.findByRole("button", { name: "YAML" }));
    await userEvent.click(screen.getByRole("button", { name: "Check this policy" }));
    expect(await screen.findByText(/has errors and can't be saved/)).toBeInTheDocument();
    expect(screen.getByText(/effect is required/)).toBeInTheDocument();
    expect(screen.getByText(/matches everything/)).toBeInTheDocument();
    expect((calls.find((c) => c.path === "/v1/policies/validate")?.body as { source_yaml: string }).source_yaml).toBe(POLICY_YAML);
  });

  it("explains a conflict when someone saved first", async () => {
    routes({ [`PUT /v1/policies/${POL}`]: () => problem(409, "CONFLICT") });
    renderWith(<AppRoutes />, { path: `/policies/${POL}` });
    await userEvent.click(await screen.findByRole("checkbox", { name: /Flagged/ }));
    await userEvent.type(screen.getByLabelText(/What changed/), "flag it");
    await userEvent.click(screen.getByRole("button", { name: "Save version 4" }));
    expect(await screen.findByText(/Someone saved a newer version/)).toBeInTheDocument();
  });

  it("is read-only for auditors", async () => {
    routes();
    renderWith(<AppRoutes />, { session: signedIn("auditor"), path: `/policies/${POL}` });
    expect(await screen.findByLabelText(/read-only for your role/)).toHaveAttribute("readonly");
    expect(screen.queryByRole("button", { name: /Save version/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Check this policy" })).toBeNull();
  });

  it("lists versions and rolls back with a note", async () => {
    const calls = routes({ [`POST /v1/policies/${POL}/rollback`]: () => json({ ...policy, version: 4 }) });
    renderWith(<AppRoutes />, { path: `/policies/${POL}` });
    await userEvent.click(await screen.findByRole("tab", { name: "Versions" }));
    await userEvent.click(await screen.findByRole("button", { name: "Roll back to v2" }));
    const dialog = screen.getByRole("dialog", { name: /Roll back protect-billing to v2/ });
    await userEvent.type(within(dialog).getByLabelText(/Why/), "v3 broke deploys");
    await userEvent.click(within(dialog).getByRole("button", { name: "Roll back to v2" }));
    await waitFor(() =>
      expect(calls.find((c) => c.path.endsWith("/rollback"))?.body).toEqual({ to_version: 2, change_note: "v3 broke deploys" }),
    );
  });

  it("tests an action against the unsaved draft", async () => {
    const calls = routes({
      "POST /v1/policies/simulate": () =>
        json({
          decision: { outcome: "require_flagged_approval", category: "HIGH", risk_score: 72, reason_code: null, matched_rules: [{ policy: "protect-billing", policy_version: 3, rule_id: "approve-billing", effect: "require_approval", enforcement: "enforce" }] },
          risk_explanation: { available: true, score: 72 },
          action_hash: "sha256:abc",
          resource: "file:workspace:billing/x",
          dry_run_matches: [],
        }),
    });
    renderWith(<AppRoutes />, { path: `/policies/${POL}` });
    await userEvent.click(await screen.findByRole("checkbox", { name: /Flagged/ }));
    await userEvent.click(screen.getByRole("tab", { name: "Test an action" }));
    await userEvent.selectOptions(await screen.findByLabelText("Start from an example"), "file_write");
    await userEvent.click(screen.getByRole("button", { name: "Test this action" }));
    expect(await screen.findByText("Needs flagged approval")).toBeInTheDocument();
    const body = calls.find((c) => c.path === "/v1/policies/simulate")?.body as Record<string, unknown>;
    expect(body.agent_id).toBe(AGENT);
    expect((body.action as { type: string }).type).toBe("file_write");
    expect(String(body.draft_source_yaml)).toContain("flagged: true");
  });

  it("creates a new policy with POST", async () => {
    const calls = routes({ "POST /v1/policies": () => json({ ...policy, policy_id: "pol_01JFAKENEW0000000000000000", version: 1 }, 201) });
    renderWith(<AppRoutes />, { path: "/policies/new" });
    expect(await screen.findByRole("heading", { name: "New policy" })).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Name"), "no-prod-deletes");
    await userEvent.click(screen.getByRole("checkbox", { name: "Delete files file_delete" }));
    await userEvent.type(screen.getByLabelText(/What changed/), "first version");
    await userEvent.click(screen.getByRole("button", { name: "Create policy" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.path === "/v1/policies")).toBe(true));
    expect((calls.find((c) => c.path === "/v1/policies" && c.method === "POST")?.body as { source_yaml: string }).source_yaml).toContain("name: no-prod-deletes");
    expect((calls.find((c) => c.path === "/v1/policies" && c.method === "POST")?.body as { source_yaml: string }).source_yaml).toContain("- file_delete");
  });
});

describe("approval alerts", () => {
  const event = {
    id: "1-0", type: "approval.requested", occurred_at: "", tenant_id: "ten_x",
    data: { approval_id: "apr_01JFAKEAPR0000000000000000", category: "HIGH", flagged: true },
  };

  it("describes the approval without any payload", () => {
    expect(notificationFor(event)).toEqual({
      title: "Flagged approval waiting",
      body: "An agent is waiting for a decision (HIGH risk).",
      tag: "apr_01JFAKEAPR0000000000000000",
      url: "/approvals/apr_01JFAKEAPR0000000000000000",
    });
    expect(notificationFor({ ...event, type: "action.decided" })).toBeNull();
  });

  it("only notifies with permission, when the tab is in the background", () => {
    const shown: string[] = [];
    class FakeNotification {
      static permission = "granted";
      onclick: (() => void) | null = null;
      constructor(title: string) {
        shown.push(title);
      }
      close() {}
    }
    vi.stubGlobal("Notification", FakeNotification);
    vi.spyOn(document, "hasFocus").mockReturnValue(false);
    expect(showApprovalAlert(event, vi.fn())).toBe(true);
    FakeNotification.permission = "denied";
    expect(showApprovalAlert(event, vi.fn())).toBe(false);
    expect(shown).toEqual(["Flagged approval waiting"]);
  });

  it("puts the waiting count in the tab title", () => {
    expect(titleFor(0)).toBe("Reinly");
    expect(titleFor(3)).toBe("(3) Reinly");
    expect(titleFor(250)).toBe("(99+) Reinly");
  });
});
