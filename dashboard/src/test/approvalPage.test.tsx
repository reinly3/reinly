import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { AppRoutes } from "../App";
import { json, mockFetch, renderWith } from "./harness";

const APR = "apr_01JFAKEAPR0000000000000000";
const HASH = `sha256:${"ab12cd34".repeat(8)}`;
const base = {
  approval_id: APR, action_id: "act_01JFAKEACT0000000000000000", agent_id: "agt_01JFAKEAGENT00000000000000", agent_name: "finance-agent",
  type: "api_call", resource: "http:https://bank.example.com/v1/refunds", category: "HIGH", risk_score: 70, flagged: true, status: "pending",
  required_approvals: 1, approvals_received: 0, created_at: "2026-12-21T06:30:00Z", expires_at: "2099-12-21T07:30:00Z",
  action_hash: HASH, confirmation_hint: "ab12cd34", votes: [], outside_agent_roles: false, you_can_decide: true,
  canonical_action: {
    schema_version: "1.0", tenant_id: "ten_x", agent_id: "agt_x", type: "api_call",
    target: { kind: "http", url: "https://bank.example.com/v1/refunds" },
    parameters: { method: "POST", body: { order: 1042, amount: 4900 }, body_encoding: "json", timeout_seconds: 30 },
  },
  context: { agent_reasoning: "Refund 49 USD, already agreed with the manager.", tool_name: "refund_tool" },
  decision: { outcome: "require_flagged_approval", category: "HIGH", risk_score: 70, reason_code: null, matched_rules: [] },
  risk_explanation: { available: true, score: 70, base: { type: "api_call", points: 15 }, floors: [], groups: [{ group: "http", raw: 30, cap: 40, points: 30, rules: [{ id: "http.sensitive_endpoint", points: 30 }] }] },
};

async function open(change: object = {}) {
  const detail = { ...base, ...change };
  mockFetch({
    "GET /v1/approvals": () => json({ items: [detail], next_cursor: null }),
    [`GET /v1/approvals/${APR}`]: () => json(detail),
    "GET /v1/kill-switch": () => json({ global_engaged: false, suspended_agents: [] }),
  });
  renderWith(<AppRoutes />, { path: `/approvals/${APR}` });
  const dialog = await screen.findByRole("dialog", { name: "Approval request" });
  await within(dialog).findByText("Why you are being asked");
  return within(dialog);
}

describe("approval page in plain words", () => {
  it("says what will happen from the payload, not from the agent's words", async () => {
    const page = await open();
    expect(page.getByText("finance-agent").parentElement).toHaveTextContent("finance-agent wants to send information to bank.example.com");
    const sent = within(page.getByRole("region", { name: "Information it sends" }));
    expect(sent.getByText("4900")).toBeInTheDocument();
    expect(page.getByText(/looks like it handles something sensitive/)).toBeInTheDocument();
    const agentBox = page.getByText("Agent's own explanation (untrusted)").parentElement as HTMLElement;
    expect(agentBox).toHaveTextContent("Refund 49 USD");
    expect(agentBox).toHaveTextContent("Reinly hasn't checked this");
  });

  it("keeps the exact payload, hash and score one click away", async () => {
    const page = await open();
    expect(page.queryByText(HASH)).toBeNull();
    expect(page.queryByText(/refund_tool/)).toBeNull();
    await userEvent.click(page.getByRole("button", { name: "Show technical details" }));
    expect(page.getByText(HASH)).toBeInTheDocument();
    expect(page.getByText("Exact payload (what will run)")).toBeInTheDocument();
    expect(page.getByText(/refund_tool/)).toBeInTheDocument();
    expect(page.getByText("70 of 100")).toBeInTheDocument();
    expect(page.getByText("http.sensitive_endpoint")).toBeInTheDocument();
  });

  it("opens the exact payload by itself when it can't explain the request", async () => {
    const page = await open({ type: "new_kind", canonical_action: { type: "new_kind", target: {}, parameters: { x: 1 } } });
    expect(page.getByRole("list", { name: "Warnings" })).toHaveTextContent("can't explain this request");
    expect(page.getByText("Exact payload (what will run)")).toBeInTheDocument();
    expect(page.getByText(HASH)).toBeInTheDocument();
  });

  it("uses plain words in the list", async () => {
    await open();
    expect(screen.getByRole("link", { name: "Call a website or API", hidden: true })).toBeInTheDocument();
  });
});
