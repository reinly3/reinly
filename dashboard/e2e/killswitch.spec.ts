import { expect, test } from "@playwright/test";

import { adminToken, go, propose, registerAgent, RUN_TESTS, signIn } from "./helpers";

// Never leave the shared test tenant stopped, even if a test fails half way.
test.afterEach(async ({ request }) => {
  const admin = await adminToken(request);
  const headers = { Authorization: `Bearer ${admin}` };
  const state = await request.get("/v1/kill-switch", { headers });
  if (state.ok() && ((await state.json()) as { global_engaged: boolean }).global_engaged) {
    await request.post("/v1/kill-switch/global/release", { headers, data: { reason: "E2E cleanup" } });
  }
});

const READ = { type: "file_read", target: { kind: "file", root: "workspace", path: "src/app.py" }, parameters: {} };

test("stop all agents refuses every agent, and release lets them act again", async ({ page, request }) => {
  const admin = await adminToken(request);
  const agent = await registerAgent(request, admin);
  const waiting = await propose(request, agent, RUN_TESTS);
  const { action_id: waitingId } = (await waiting.json()) as { action_id: string };

  await signIn(page, "ADMIN");
  await page.getByRole("button", { name: "Stop all agents" }).click();
  const dialog = page.getByRole("alertdialog", { name: "Stop all agents" });
  const confirm = dialog.getByRole("button", { name: "Stop all agents" });
  await dialog.getByLabel(/Reason/).fill("E2E: checking the global stop");
  await dialog.getByLabel(/to confirm/).fill("stop all agents");
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(/to confirm/).fill("STOP ALL AGENTS");
  await confirm.click();
  await expect(page.getByText("All agents stopped")).toBeVisible();

  try {
    const refused = await propose(request, agent, READ);
    expect(refused.status()).toBe(403);
    expect(((await refused.json()) as { code: string }).code).toBe("KILL_SWITCH_ACTIVE");
    const before = await request.get(`/v1/actions/${waitingId}`, { headers: { Authorization: `Bearer ${agent.token}` } });
    expect(((await before.json()) as { status: string }).status).toBe("rejected");
  } finally {
    await page.getByRole("button", { name: "Release stop" }).click();
    const release = page.getByRole("alertdialog", { name: "Release the stop" });
    await release.getByLabel(/Reason/).fill("E2E: done");
    await release.getByRole("button", { name: "Release stop" }).click();
    await expect(page.getByText("All agents running")).toBeVisible();
  }
  const allowed = await propose(request, agent, READ);
  expect([200, 202]).toContain(allowed.status());
});

test("suspending one agent refuses only that agent", async ({ page, request }) => {
  const admin = await adminToken(request);
  const target = await registerAgent(request, admin);
  const other = await registerAgent(request, admin);

  await signIn(page, "ADMIN");
  await go(page, `/agents/${target.agentId}`);
  await page.getByRole("button", { name: `Suspend ${target.name}` }).click();
  const dialog = page.getByRole("alertdialog", { name: `Suspend ${target.name}` });
  await dialog.getByLabel(/Reason/).fill("E2E: suspend one");
  await dialog.getByRole("button", { name: `Suspend ${target.name}` }).click();
  await expect(page.getByRole("button", { name: `Resume ${target.name}` })).toBeVisible();

  expect((await propose(request, target, READ)).status()).toBe(403);
  expect([200, 202]).toContain((await propose(request, other, READ)).status());
});
