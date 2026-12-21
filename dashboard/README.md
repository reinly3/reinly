# Reinly dashboard

The admin web app for Reinly: overview, pending approvals, live activity, agents, policies, risk, audit log and the emergency stop. React + TypeScript + Vite ([ADR-0003](../docs/architecture/adr/0003-tech-stack.md)); the look follows the design system in [`docs/design/`](../docs/design/DESIGN_SYSTEM.md).

## Run it locally

You need Node 22.12 or newer and the API running on port 8000 (`make run`, see the root README).

```bash
cd dashboard
npm ci          # installs exactly what package-lock.json lists
npm run dev     # http://localhost:5173, /v1 is proxied to the API
```

Sign in with an admin account (the seeded bootstrap admin, or a user made with `python -m reinly_server.auth.cli create-user`). Point the proxy at another API with `REINLY_API_URL=http://host:port npm run dev`.

## Checks

```bash
npm run check   # ESLint, tsc, Vitest, and the API-types drift check
npm run build   # production build into dist/
```

`src/api/schema.d.ts` is generated from `docs/architecture/api/openapi.yaml`. After changing the spec, run `npm run gen:api` and commit the result; CI fails if they differ.

## How it is put together

| Path | What it does |
|---|---|
| `src/auth/session.ts` | Sign-in, token refresh (one at a time, since refresh tokens are single-use), sign-out. Tokens live in memory only. |
| `src/api/client.ts` | Typed client over the OpenAPI types; adds the token, refreshes once on 401 and retries. |
| `src/api/queries.ts` | React Query hooks for each view. |
| `src/live/sse.ts` | Fetch-based SSE client for `/v1/events/stream`: resume with Last-Event-ID, de-duplication, backoff, `resync.required`. |
| `src/live/LiveProvider.tsx` | Turns live events into cache invalidations, so open views refresh themselves. |
| `src/components/` | Design-system pieces: risk badge, decision path, drawer, modal, payload and untrusted boxes, stop control. |
| `src/pages/` | One file per screen. |

## Security rules for this code

- Agent-written text is rendered as text, never as HTML (ESLint forbids `dangerouslySetInnerHTML`), and is always labelled untrusted.
- Tokens are never stored in `localStorage`/`sessionStorage` (ESLint forbids `localStorage`) and never put in URLs.
- The UI hides what a role can't do, but the API enforces every permission; the UI is not the control.
- Approvals show the exact payload and hash. Flagged approvals need the typed hash prefix, and the dashboard never shows that prefix as a hint.
