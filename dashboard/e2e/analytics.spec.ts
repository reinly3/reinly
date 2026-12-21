import { expect, test } from "@playwright/test";

import { adminToken, go, propose, registerAgent, RUN_TESTS, signIn } from "./helpers";

/** Phase 16: risk analytics reflect real proposals, and alert rules are managed in the UI. */
test("risk monitoring shows today's actions and the riskiest agents", async ({ page, request }) => {
  const admin = await adminToken(request);
  const agent = await registerAgent(request, admin);
  const proposed = await propose(request, agent, RUN_TESTS);
  expect(proposed.status()).toBe(202);

  await signIn(page, "ADMIN");
  await go(page, "/risk");
  await expect(page.getByRole("heading", { level: 1, name: "Risk monitoring" })).toBeVisible();
  await expect(page.getByLabel("Totals for the range")).toBeVisible();
  await page.getByRole("button", { name: "Show as a table" }).click();
  const today = new Date().toISOString().slice(0, 10);
  await expect(page.getByRole("cell", { name: today, exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Last 7 days" }).click();
  await expect(page.getByRole("button", { name: "Last 7 days" })).toHaveAttribute("aria-pressed", "true");
});

test("a super admin creates, switches off and deletes an alert rule", async ({ page }) => {
  const name = `e2e-rule-${Date.now().toString(36)}`;
  await signIn(page, "ADMIN");
  await go(page, "/alerts");
  await page.getByLabel("Name").fill(name);
  await page.getByLabel("Measure").selectOption("pending_approvals");
  await page.getByLabel("Fire at or above").fill("25");
  await page.getByRole("button", { name: "Create rule" }).click();
  const row = page.getByRole("row").filter({ has: page.getByRole("cell", { name, exact: true }) });
  await expect(row).toContainText("Approvals waiting (now) at or above 25");
  await row.getByRole("button", { name: `Turn off ${name}` }).click();
  await expect(row.getByRole("button", { name: `Turn on ${name}` })).toBeVisible();
  page.once("dialog", (dialog) => void dialog.accept());
  await row.getByRole("button", { name: `Delete ${name}` }).click();
  await expect(row).toHaveCount(0);
});

test("an approver can read insights and alerts but not change rules", async ({ page }) => {
  await signIn(page, "APPROVER");
  await go(page, "/insights");
  await expect(page.getByRole("heading", { level: 1, name: "Insights" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Download last week's report" })).toBeVisible();
  await go(page, "/alerts");
  await expect(page.getByRole("heading", { level: 1, name: "Alerts" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Create rule" })).toHaveCount(0);
});
