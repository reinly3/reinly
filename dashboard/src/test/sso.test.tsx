import { screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { AppRoutes } from "../App";
import { Session } from "../auth/session";
import { json, mockFetch, renderWith, user } from "./harness";

const tokens = { access_token: "a", refresh_token: "r", expires_in: 900, user: user("approver") };
const empty = { items: [], next_cursor: null };
const running = { global_engaged: false, global_reason: null, global_changed_by: null, global_changed_at: null, suspended_agents: [] };

afterEach(() => window.history.replaceState(null, "", "/"));

describe("single sign-on", () => {
  it("offers the SSO button when it's configured, and explains SSO errors", async () => {
    mockFetch({ "GET /v1/admin/auth/oidc/config": () => json({ enabled: true, label: "Sign in with Okta", password_login: true }) });
    renderWith(<AppRoutes />, { session: new Session(), path: "/login?sso_error=no_account" });
    const button = await screen.findByRole("link", { name: "Sign in with Okta" });
    expect(button.getAttribute("href")).toBe("/v1/admin/auth/oidc/start?next=%2F");
    expect(screen.getByRole("alert")).toHaveTextContent("there's no Reinly account for you");
  });

  it("hides the button when SSO is off", async () => {
    const calls = mockFetch({ "GET /v1/admin/auth/oidc/config": () => json({ enabled: false, label: "", password_login: true }) });
    renderWith(<AppRoutes />, { session: new Session(), path: "/login" });
    await waitFor(() => expect(calls.some((c) => c.path === "/v1/admin/auth/oidc/config")).toBe(true));
    expect(screen.queryByRole("link", { name: /sign/i })).toBeNull();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();
  });

  it("trades the handoff code from the URL fragment and removes it from the address bar", async () => {
    const calls = mockFetch({
      "POST /v1/admin/auth/oidc/exchange": () => json(tokens),
      "GET /v1/metrics/overview": () => json({}),
      "GET /v1/approvals": () => json(empty),
      "GET /v1/actions": () => json(empty),
      "GET /v1/agents": () => json(empty),
      "GET /v1/kill-switch": () => json(running),
      "GET /v1/events/stream": () => new Response(null, { status: 503 }),
    });
    window.history.replaceState(null, "", "/login/sso#handoff=one-time-code-from-the-api&next=%2Fapprovals");
    const session = new Session();
    renderWith(<AppRoutes />, { session, path: "/login/sso" });
    await waitFor(() => expect(session.snapshot.user?.email).toBe("approver@example.test"));
    expect(calls.find((c) => c.path === "/v1/admin/auth/oidc/exchange")?.body).toEqual({ handoff: "one-time-code-from-the-api" });
    expect(window.location.hash).toBe("");
    expect(await screen.findByRole("heading", { level: 1, name: "Pending approvals" })).toBeInTheDocument();
  });
});
