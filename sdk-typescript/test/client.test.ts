import { afterEach, describe, expect, it } from "vitest";

import {
  ActionBlocked,
  AgentSuspended,
  ApprovalRejected,
  ApprovalTimeout,
  AuthenticationError,
  ConfigurationError,
  ExecutionFailed,
  GovernanceUnavailable,
  InvalidAction,
  KillSwitchActive,
  Reinly,
  actions,
  rejectionMessage,
} from "../src/index.js";
import type { ReinlyOptions } from "../src/index.js";
import { MockReinlyServer, type MockOptions } from "../src/testing.js";

const servers: MockReinlyServer[] = [];
afterEach(async () => {
  await Promise.all(servers.splice(0).map((s) => s.stop()));
});

async function setup(mock: MockOptions = {}, options: Partial<ReinlyOptions> = {}) {
  const server = await new MockReinlyServer(mock).start();
  servers.push(server);
  const reinly = new Reinly({
    baseUrl: server.url, apiKey: server.apiKey, environment: "test",
    backoffBase: 0.01, backoffMax: 0.02, ...options,
  });
  return { server, reinly };
}

const ls = actions.terminal({ argv: ["ls"] });

describe("configuration", () => {
  it("refuses plain http outside development and has no fail-open option", () => {
    expect(() => new Reinly({ baseUrl: "http://reinly.example.com", apiKey: "k" })).toThrow(ConfigurationError);
    expect(() => new Reinly({ baseUrl: "https://r.example.com", apiKey: "" })).toThrow(ConfigurationError);
    expect(
      () => new Reinly({ baseUrl: "https://r.example.com", apiKey: "k", onUnavailable: "allow" as never }),
    ).toThrow(/no fail-open/);
    expect(
      () => new Reinly({ baseUrl: "https://r.example.com", apiKey: "k", onUnavailable: "raise_only_in_dev" }),
    ).toThrow(/REINLY_ENV=local/);
    expect(new Reinly({ baseUrl: "http://localhost:8000", apiKey: "k" }).config.enforcement).toBe("gateway");
  });

  it("reads REINLY_* from the environment", () => {
    const saved = { ...process.env };
    Object.assign(process.env, { REINLY_BASE_URL: "https://r.example.com", REINLY_API_KEY: "k", REINLY_ENFORCEMENT: "advisory" });
    try {
      const reinly = Reinly.fromEnv({ framework: "custom" });
      expect(reinly.config.baseUrl).toBe("https://r.example.com");
      expect(reinly.config.enforcement).toBe("advisory");
      expect(reinly.config.framework).toBe("custom");
    } finally {
      process.env = saved;
    }
  });
});

describe("actions", () => {
  it("builds canonical actions", () => {
    expect(actions.fileDelete("ws", "build", { recursive: true })).toEqual({
      schema_version: "1.0", type: "file_delete", target: { kind: "file", root: "ws", path: "build" },
      parameters: { recursive: true }, context: {},
    });
    expect(actions.apiCall("https://api.example.com/x", "post", { credentialRef: "crm" }).parameters).toEqual({
      method: "POST", credential_ref: "crm",
    });
    expect(actions.describe(actions.fileRead("ws", "a.txt"))).toBe("file:ws:a.txt");
    expect(() => actions.terminal({} as never)).toThrow(TypeError);
    expect(actions.terminal({ shell: "ls | wc" }).parameters).toEqual({ shell: "ls | wc" });
  });
});

describe("gateway mode", () => {
  it("runs allowed actions through the gateway and tags the SDK", async () => {
    const { server, reinly } = await setup({ gatewayResult: { stdout: "hi\n" } });
    const status = await reinly.run(ls);
    expect(status.status).toBe("succeeded");
    expect(status.result?.["stdout"]).toBe("hi\n");
    const sent = server.proposals[0] as { action: { context: Record<string, string> }; idempotency_key: string };
    expect(sent.action.context["sdk_version"]).toMatch(/^reinly-typescript\//);
    expect(sent.idempotency_key).toMatch(/^[0-9a-f]{32}$/);
  });

  it("throws the right error for each refusal", async () => {
    const { reinly } = await setup({ decide: () => "deny" });
    const error = await reinly.run(ls).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ActionBlocked);
    expect(rejectionMessage(error as ActionBlocked)).toContain("Do not retry");
  });

  it("reports gateway failures as execution errors", async () => {
    const { reinly } = await setup({ executionStatus: "failed" });
    await expect(reinly.run(ls)).rejects.toBeInstanceOf(ExecutionFailed);
  });

  it("waits for a human and executes after approval", async () => {
    const { server, reinly } = await setup({ decide: () => "approval" });
    const run = reinly.run(ls);
    server.approve(await server.pendingAction());
    expect((await run).status).toBe("succeeded");
  });

  it("raises when the reviewer rejects, or nobody answers in time", async () => {
    const { server, reinly } = await setup({ decide: () => "approval" });
    const rejected = reinly.run(ls).catch((e: unknown) => e);
    server.reject(await server.pendingAction(), "too risky");
    const error = await rejected;
    expect(error).toBeInstanceOf(ApprovalRejected);
    expect((error as ApprovalRejected).approverReason).toBe("too risky");
    await expect(reinly.authorize(ls, { timeout: 0.2 })).rejects.toBeInstanceOf(ApprovalTimeout);
  });
});

describe("advisory mode", () => {
  it("runs the function only when allowed and reports the outcome", async () => {
    const { server, reinly } = await setup();
    const ran: string[] = [];
    const remove = reinly.governed(
      (path: string) => actions.fileDelete("ws", path),
      async (path: string) => {
        ran.push(path);
        return `deleted ${path}`;
      },
      { mode: "advisory", name: "remove" },
    );
    expect(await remove("build")).toBe("deleted build");
    expect(ran).toEqual(["build"]);
    expect(server.reports[0]).toMatchObject({ status: "succeeded", summary: "remove completed" });
  });

  it("never runs a refused function, and reports a failing one", async () => {
    const { server, reinly } = await setup({ decide: (a) => (a["type"] === "file_delete" ? "deny" : "allow") });
    const ran: string[] = [];
    const remove = reinly.governed((p: string) => actions.fileDelete("ws", p), (p: string) => void ran.push(p), {
      mode: "advisory",
    });
    await expect(remove("build")).rejects.toBeInstanceOf(ActionBlocked);
    expect(ran).toEqual([]);
    await expect(
      reinly.section(actions.fileRead("ws", "x"), () => {
        throw new Error("disk on fire");
      }),
    ).rejects.toThrow("disk on fire");
    expect(server.reports.at(-1)).toMatchObject({ status: "failed", error_message: "Error: disk on fire" });
  });
});

describe("failures fail closed", () => {
  it("retries idempotent calls, then throws GovernanceUnavailable without running anything", async () => {
    const { server, reinly } = await setup({}, { maxRetries: 2, circuitFailureThreshold: 50 });
    let ran = false;
    const tool = reinly.governed(() => ls, () => { ran = true; }, { mode: "advisory" });
    server.failNext(3, 503);
    await expect(tool()).rejects.toBeInstanceOf(GovernanceUnavailable);
    expect(ran).toBe(false);
    server.failNext(2, 503);
    await expect(reinly.run(ls)).resolves.toMatchObject({ status: "succeeded" }); // recovered by retries
  });

  it("does not retry a non-idempotent result report", async () => {
    const { server, reinly } = await setup({}, { maxRetries: 3 });
    const status = await reinly.authorize(ls, { enforcement: "advisory" });
    server.failNext(1, 503);
    await expect(reinly.report(status.actionId, "succeeded", { startedAt: new Date().toISOString() })).rejects.toBeInstanceOf(
      GovernanceUnavailable,
    );
    expect(server.requests.filter(([, p]) => p.endsWith("/result"))).toHaveLength(1);
  });

  it("opens the circuit after repeated failures", async () => {
    const { server, reinly } = await setup({}, { maxRetries: 0, circuitFailureThreshold: 2, circuitResetSeconds: 60 });
    server.failNext(2, 502);
    await expect(reinly.run(ls)).rejects.toBeInstanceOf(GovernanceUnavailable);
    await expect(reinly.run(ls)).rejects.toBeInstanceOf(GovernanceUnavailable);
    const before = server.requests.length;
    await expect(reinly.run(ls)).rejects.toMatchObject({ code: "CIRCUIT_OPEN" });
    expect(server.requests.length).toBe(before); // nothing was sent
  });

  it("treats an unreachable server as unavailable", async () => {
    const reinly = new Reinly({ baseUrl: "http://127.0.0.1:9", apiKey: "k", environment: "test", maxRetries: 0 });
    await expect(reinly.run(ls)).rejects.toBeInstanceOf(GovernanceUnavailable);
  });

  it("maps auth, validation and unknown statuses to errors", async () => {
    const { server } = await setup();
    const wrongKey = new Reinly({ baseUrl: server.url, apiKey: "rk_wrong", environment: "test" });
    await expect(wrongKey.run(ls)).rejects.toBeInstanceOf(AuthenticationError);
    const { server: s2, reinly } = await setup();
    s2.failNext(1, 422, "VALIDATION_ERROR");
    await expect(reinly.run(ls)).rejects.toBeInstanceOf(InvalidAction);
  });

  it("refreshes an expired token once", async () => {
    const { server, reinly } = await setup();
    await reinly.run(ls);
    server.expireTokens();
    await expect(reinly.run(ls)).resolves.toMatchObject({ status: "succeeded" });
    expect(server.requests.filter(([, p]) => p === "/v1/auth/token")).toHaveLength(2);
  });
});

describe("kill switch", () => {
  it("refuses at the server when the agent is suspended or everything is stopped", async () => {
    const { server, reinly } = await setup();
    server.suspend();
    await expect(reinly.run(ls)).rejects.toBeInstanceOf(AgentSuspended);
    server.resume();
    server.engageGlobal();
    const error = await reinly.run(ls).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(KillSwitchActive);
    expect(rejectionMessage(error as KillSwitchActive)).toMatch(/stop/i);
  });

  it("stops locally once the watcher sees the stop", async () => {
    const { server, reinly } = await setup();
    server.engageGlobal();
    reinly.watchKillSwitch(0.05);
    await new Promise((r) => setTimeout(r, 150));
    const before = server.proposals.length;
    await expect(reinly.run(ls)).rejects.toBeInstanceOf(KillSwitchActive);
    expect(server.proposals.length).toBe(before); // refused without calling the API
    reinly.close();
  });
});
