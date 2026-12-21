import { expect, it, vi } from "vitest";

import { main } from "../examples/plain-agent.js";

it("the plain agent example runs offline against the mock server", async () => {
  const log = vi.spyOn(console, "log").mockImplementation(() => undefined);
  const saved = process.env["REINLY_BASE_URL"];
  delete process.env["REINLY_BASE_URL"];
  try {
    await main();
  } finally {
    if (saved !== undefined) process.env["REINLY_BASE_URL"] = saved;
  }
  const out = log.mock.calls.map((c) => String(c[0])).join("\n");
  log.mockRestore();
  expect(out).toContain("remember to ship");
  expect(out).toContain("deleted build");
});
