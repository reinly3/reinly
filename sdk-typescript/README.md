# @reinly/sdk: the Reinly TypeScript/Node SDK

Govern what your AI agent is allowed to do from Node.js (20+). Every governed call is checked by Reinly before it runs: policies, risk scoring and, when needed, human approval. In gateway mode, Reinly's gateway runs the action itself, so the agent never holds production credentials.

It has no runtime dependencies (it uses the built-in `fetch`) and follows the same rules as the [Python SDK](../sdk-python):

- **It fails closed.** If Reinly can't decide, the call is not made and `GovernanceUnavailable` is thrown. There is no fail-open setting.
- **It retries safely.** Only idempotent requests are retried, with backoff. Proposals always carry an idempotency key, so a retry never creates a duplicate.
- **It handles tokens.** The API key is exchanged for a short-lived agent token, refreshed automatically, and sent only to the token endpoint.
- **It has a circuit breaker.** After repeated failures, calls fail at once for 30 s instead of piling up.

```ts
import { Reinly, actions, ActionRejected, rejectionMessage } from "@reinly/sdk";

const reinly = Reinly.fromEnv(); // REINLY_BASE_URL, REINLY_API_KEY, REINLY_ENV

// Gateway mode: Reinly decides, waits for a human if needed, and runs it.
const done = await reinly.run(actions.terminal({ argv: ["npm", "test"] }));
console.log(done.result?.stdout);

// Advisory mode: your code runs it after Reinly allows it; the outcome is reported.
const deleteDir = reinly.governed(
  (path: string) => actions.fileDelete("workspace", path, { recursive: true }),
  (path: string) => fs.rm(path, { recursive: true }),
  { mode: "advisory", name: "delete_dir" },
);

try {
  await deleteDir("build");
} catch (error) {
  if (error instanceof ActionRejected) return rejectionMessage(error); // tell the model; don't retry
  throw error; // GovernanceUnavailable and anything else: stop
}
```

| Call | What it does |
|---|---|
| `run(action)` | Gateway mode, end to end: propose, wait, execute, return the finished status |
| `authorize(action)` | Propose and wait. Throws on refusal |
| `section(action, body)` | Advisory mode for a block: authorise, run `body`, report |
| `governed(build, fn, opts)` | Wrap a function or tool so every call is governed |
| `propose` / `get` / `wait` / `execute` / `cancel` / `report` | The low-level API |
| `watchKillSwitch()` | Poll `/v1/agents/me`; once stopped, calls are refused locally at once |

Errors mirror the Python SDK:

- `ActionBlocked`, `ApprovalRejected`, `ApprovalTimeout`, `AgentSuspended`, `KillSwitchActive` and `ActionCancelled`, all subclasses of `ActionRejected`;
- `GovernanceUnavailable`, `AuthenticationError`, `InvalidAction` and `RateLimited`;
- `ExecutionFailed`, `ExecutionTimeout` and `GatewayRejected`.

## TLS and mutual TLS

The SDK uses Node's built-in `fetch`, which trusts the system CA store. If your Reinly server uses a private CA, or requires client certificates (mutual TLS, `REINLY_TLS_CLIENT_AUTH=required` on the server), pass a `fetch` that carries those TLS options. Node's `fetch` is built on [undici](https://github.com/nodejs/undici); install it in your own project and give the SDK a dispatcher:

```ts
import { readFileSync } from "node:fs";
import { Agent, fetch as undiciFetch } from "undici";
import { Reinly } from "@reinly/sdk";

const dispatcher = new Agent({
  connect: {
    ca: readFileSync("/etc/reinly/ca.pem"),
    cert: readFileSync("/etc/reinly/agent.pem"),
    key: readFileSync("/etc/reinly/agent.key"),
  },
});

const reinly = new Reinly({
  baseUrl: "https://reinly.internal",
  apiKey: process.env.REINLY_API_KEY!,
  fetch: ((url, init) => undiciFetch(url, { ...init, dispatcher })) as typeof fetch,
});
```

The SDK itself stays free of runtime dependencies. A failed handshake (no certificate, or a certificate from another CA) is reported as `GovernanceUnavailable`, and the governed call is not made.

## Testing your agent

`@reinly/sdk/testing` has `MockReinlyServer`, a fake of the agent API. Use it to approve, reject, suspend, stop everything or inject failures in your tests:

```ts
import { MockReinlyServer } from "@reinly/sdk/testing";

const server = await new MockReinlyServer({ decide: (a) => (a.type === "file_delete" ? "deny" : "allow") }).start();
const reinly = new Reinly({ baseUrl: server.url, apiKey: server.apiKey, environment: "test" });
```

`examples/plain-agent.ts` runs offline against the mock server.

## Development

```bash
cd sdk-typescript
npm ci
npm run check    # eslint, tsc, vitest, build
```

Framework adapters (LangChain.js, the Vercel AI SDK and others) build on `governed()` and aren't part of this core package yet.
