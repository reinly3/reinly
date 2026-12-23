import { expect, test } from "@playwright/test";

import { adminToken, approvalRow, go, propose, registerAgent, RUN_TESTS, signIn } from "./helpers";

test("an approver approves a waiting action and the agent sees it", async ({ page, request }) => {
  const admin = await adminToken(request);
  const agent = await registerAgent(request, admin);
  const proposed = await propose(request, agent, RUN_TESTS);
  expect(proposed.status()).toBe(202);
  const { action_id: actionId } = (await proposed.json()) as { action_id: string };

  await signIn(page, "APPROVER");
  await page.getByRole("link", { name: /Pending approvals/ }).click();
  await (await approvalRow(page, agent.name)).click();
  const drawer = page.getByRole("dialog", { name: "Approval request" });
  await expect(drawer.getByText(`${agent.name} wants to run a command`)).toBeVisible();
  await expect(drawer.getByText("pytest -q", { exact: true })).toBeVisible();
  await drawer.getByRole("button", { name: "Show technical details" }).click();
  await expect(drawer.getByText("Exact payload (what will run)")).toBeVisible();
  await expect(drawer.getByText('"pytest"')).toBeVisible();
  await expect(drawer.getByText("Agent's own explanation (untrusted)")).toBeVisible();

  const approve = drawer.getByRole("button", { name: "Approve this action" });
  await expect(approve).toBeDisabled();
  await drawer.getByLabel(/Reason/).fill("E2E: running the tests is fine");
  await approve.click();
  await expect(page.getByRole("status").filter({ hasText: "Approved" })).toBeVisible();

  const status = await request.get(`/v1/actions/${actionId}`, { headers: { Authorization: `Bearer ${agent.token}` } });
  expect(((await status.json()) as { status: string }).status).toBe("approved");
});

test("a rejection is recorded with its reason", async ({ page, request }) => {
  const admin = await adminToken(request);
  const agent = await registerAgent(request, admin);
  const proposed = await propose(request, agent, RUN_TESTS);
  const { action_id: actionId } = (await proposed.json()) as { action_id: string };

  await signIn(page, "APPROVER");
  await go(page, "/approvals");
  await (await approvalRow(page, agent.name)).click();
  const drawer = page.getByRole("dialog", { name: "Approval request" });
  await drawer.getByLabel(/Reason/).fill("E2E: not today");
  await drawer.getByRole("button", { name: "Reject" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Rejected" })).toBeVisible();

  const status = await request.get(`/v1/actions/${actionId}`, { headers: { Authorization: `Bearer ${agent.token}` } });
  expect(((await status.json()) as { status: string }).status).toBe("rejected");
});
