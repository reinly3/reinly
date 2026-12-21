import { defineConfig, devices } from "@playwright/test";

/**
 * End-to-end tests (13.7.6) against a real API: the CI job starts PostgreSQL, Redis and the API,
 * seeds an admin and an approver, then runs these. Locally: start the API (make run), set the
 * E2E_* variables (see e2e/README.md) and run `npm run e2e`.
 */
const executablePath = process.env.CHROME_PATH || undefined;

export default defineConfig({
  testDir: "e2e",
  timeout: 30_000,
  expect: { timeout: 10_000 },
  fullyParallel: false, // the tests share one tenant and the global stop
  workers: 1,
  retries: 0,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:5173",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], launchOptions: { executablePath } } }],
  webServer: {
    command: "npx vite --port 5173 --strictPort",
    url: "http://localhost:5173",
    reuseExistingServer: !process.env.CI,
    timeout: 60_000,
  },
});
