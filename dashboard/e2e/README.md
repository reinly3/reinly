# Dashboard end-to-end tests

Playwright tests that drive the real dashboard against a real API (13.7.6), plus the accessibility pass (13.7.7, axe-core).

CI runs them in the `Dashboard end-to-end` job, which starts PostgreSQL, Redis and the API, seeds an admin, creates an approver and generates fresh passwords for both on every run.

To run them locally:

1. Start PostgreSQL and Redis, and run the API on port 8000 with the seeded data (see the root README).
2. Create two users if you don't have them, a super admin and an approver (`python -m reinly_server.auth.cli create-user ...`).
3. Set the credentials in your shell (never commit them):
   ```bash
   export E2E_ADMIN_EMAIL=... E2E_ADMIN_PASSWORD=... E2E_APPROVER_EMAIL=... E2E_APPROVER_PASSWORD=...
   ```
4. `npx playwright install chromium` once, or set `CHROME_PATH` to a local Chrome, then `npm run e2e`.

The tests engage and release the global stop, so don't point them at a shared environment.
