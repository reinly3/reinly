import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

import { go, signIn } from "./helpers";

/** Accessibility pass (13.7.7): no serious or critical axe violations on the main screens. */
const PAGES = ["/", "/approvals", "/activity", "/agents", "/policies", "/policies/new", "/policies/new?kind=role", "/risk", "/insights", "/alerts", "/audit", "/costs"];

test("main screens have no serious accessibility violations", async ({ page }) => {
  await signIn(page, "ADMIN");
  for (const path of PAGES) {
    await go(page, path);
    await expect(page.locator("main h1").first()).toBeVisible();
    await expect(page.getByText("Loading…")).toHaveCount(0);
    const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
    const serious = results.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
    expect(serious.map((v) => `${path}: ${v.id} (${v.nodes.length}) ${v.help}`)).toEqual([]);
  }
});

test("the sign-in page is accessible", async ({ page }) => {
  await page.goto("/login");
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(results.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => v.id)).toEqual([]);
});

test("on a phone the stop button stays visible and nothing scrolls sideways", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await signIn(page, "ADMIN");
  await expect(page.getByRole("button", { name: /Stop all agents|Release stop/ })).toBeVisible();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);
});

test("everything in the top bar and menu is reachable by keyboard", async ({ page }) => {
  await signIn(page, "ADMIN");
  const reached = new Set<string>();
  for (let i = 0; i < 25; i++) {
    await page.keyboard.press("Tab");
    const label = await page.evaluate(() => (document.activeElement as HTMLElement | null)?.innerText?.trim() ?? "");
    if (label) reached.add(label.split("\n")[0] ?? label);
  }
  for (const name of ["Skip to content", "Overview", "Live activity", "Agents", "Sign out", "Stop all agents"]) {
    expect([...reached].some((r) => r.startsWith(name)), `${name} not reached; got ${[...reached].join(", ")}`).toBe(true);
  }
});
