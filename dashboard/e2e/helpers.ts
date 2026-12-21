import { expect, type APIRequestContext, type Page } from "@playwright/test";

/** Credentials come from the environment (CI generates them per run; nothing is committed). */
export function creds(role: "ADMIN" | "APPROVER"): { email: string; password: string } {
  const email = process.env[`E2E_${role}_EMAIL`];
  const password = process.env[`E2E_${role}_PASSWORD`];
  if (!email || !password) throw new Error(`Set E2E_${role}_EMAIL and E2E_${role}_PASSWORD`);
  return { email, password };
}

export async function signIn(page: Page, role: "ADMIN" | "APPROVER"): Promise<void> {
  const { email, password } = creds(role);
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
}

export async function adminToken(request: APIRequestContext): Promise<string> {
  const response = await request.post("/v1/admin/auth/login", { data: creds("ADMIN") });
  expect(response.ok()).toBeTruthy();
  return ((await response.json()) as { access_token: string }).access_token;
}

export interface TestAgent {
  agentId: string;
  name: string;
  token: string;
}

/** Register an agent through the API and exchange its key for a token. */
export async function registerAgent(request: APIRequestContext, admin: string, roles = ["developer"]): Promise<TestAgent> {
  const name = `e2e-${Date.now().toString(36)}-${Math.floor(Math.random() * 1e6).toString(36)}`;
  const created = await request.post("/v1/agents", {
    headers: { Authorization: `Bearer ${admin}` },
    data: { name, roles, enforcement_mode: "gateway", max_advisory_category: "MEDIUM" },
  });
  expect(created.status(), await created.text()).toBe(201);
  const body = (await created.json()) as { agent: { agent_id: string }; api_key: { api_key: string } };
  const token = await request.post("/v1/auth/token", { headers: { Authorization: `Bearer ${body.api_key.api_key}` } });
  expect(token.ok()).toBeTruthy();
  return { agentId: body.agent.agent_id, name, token: ((await token.json()) as { access_token: string }).access_token };
}

export async function propose(request: APIRequestContext, agent: TestAgent, action: Record<string, unknown>) {
  return request.post("/v1/actions", {
    headers: { Authorization: `Bearer ${agent.token}` },
    data: { action: { schema_version: "1.0", ...action }, wait_seconds: 0 },
  });
}

export const RUN_TESTS = {
  type: "terminal_exec",
  target: { kind: "terminal", sandbox: "default" },
  parameters: { argv: ["pytest", "-q"] },
  context: { agent_reasoning: "Running the test suite before the release." },
};

/**
 * Navigate inside the app without reloading. Sessions live in memory only, so page.goto()
 * after signing in would sign the user out (by design).
 */
export async function go(page: Page, path: string): Promise<void> {
  await page.evaluate((to) => {
    window.history.pushState({}, "", to);
    window.dispatchEvent(new PopStateEvent("popstate"));
  }, path);
  await expect(page.getByRole("heading", { name: "Sign in to Reinly" })).toHaveCount(0);
}

/**
 * The pending-approvals row for this agent. Waits for that page first: the overview also lists
 * waiting approvals, and agent names can share a prefix, so match the cell exactly.
 */
export async function approvalRow(page: Page, agentName: string) {
  await expect(page.getByRole("heading", { level: 1, name: "Pending approvals" })).toBeVisible();
  const row = page.getByRole("row").filter({ has: page.getByRole("cell", { name: agentName, exact: true }) });
  await expect(row).toHaveCount(1);
  return row;
}
