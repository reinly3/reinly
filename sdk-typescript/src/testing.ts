/**
 * An in-process fake of the Reinly API for tests (mirrors the Python `reinly.testing`).
 *
 *     import { MockReinlyServer } from "@reinly/sdk/testing";
 *     const server = await new MockReinlyServer({
 *       decide: (a) => (a.type === "file_delete" ? "approval" : "allow"),
 *     }).start();
 *     const reinly = new Reinly({ baseUrl: server.url, apiKey: server.apiKey, environment: "test" });
 *     ...
 *     await server.stop();
 *
 * It speaks the same JSON as the real API for the agent endpoints (token exchange, propose,
 * long-poll, execute, cancel, result, /v1/agents/me) and has hooks to approve, reject,
 * expire, suspend, stop everything and inject failures. It is a test double: no policy
 * engine, no risk scoring, no security.
 */

import { type IncomingMessage, type Server, type ServerResponse, createServer } from "node:http";
import type { AddressInfo } from "node:net";

export type Verdict = "allow" | "deny" | "approval" | "flagged" | "prohibited_pattern" | "no_permission";
type Json = Record<string, unknown>;
type Record_ = Json & { action_id: string; status: string; payload: Json; approval: Json | null; auto_execute: boolean };

const CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
const fakeId = (prefix: string, n: number) => {
  let digits = "";
  for (let i = 0; i < 26; i++) digits = (CROCKFORD[Math.floor(n / 32 ** i) % 32] ?? "0") + digits;
  return `${prefix}_${digits}`;
};
const now = () => new Date().toISOString();

export interface MockOptions {
  apiKey?: string;
  decide?: (action: Json) => Verdict;
  gatewayResult?: Json;
  executionStatus?: "succeeded" | "failed" | "timeout" | "rejected";
  tokenTtlSeconds?: number;
}

export class MockReinlyServer {
  readonly apiKey: string;
  decide: (action: Json) => Verdict;
  gatewayResult: Json;
  executionStatus: NonNullable<MockOptions["executionStatus"]>;
  readonly agentId = fakeId("agt", 1);
  readonly actions = new Map<string, Record_>();
  readonly reports: Json[] = [];
  readonly proposals: Json[] = [];
  readonly requests: [string, string][] = [];
  agentStatus: "active" | "suspended" | "deactivated" = "active";
  globalStop = false;
  url = "";

  private server: Server | null = null;
  private ids = 100;
  private tokens = new Set<string>();
  private expireTokensOnce = false;
  private failures: [number, string][] = [];
  private idempotency = new Map<string, string>();
  private waiters = new Set<() => void>();
  private readonly tokenTtl: number;

  constructor(options: MockOptions = {}) {
    this.apiKey = options.apiKey ?? `rk_test_${"x".repeat(43)}`;
    this.decide = options.decide ?? (() => "allow");
    this.gatewayResult = options.gatewayResult ?? { stdout: "ok\n", exit_code: 0 };
    this.executionStatus = options.executionStatus ?? "succeeded";
    this.tokenTtl = options.tokenTtlSeconds ?? 900;
  }

  async start(): Promise<this> {
    this.server = createServer((req, res) => void this.handle(req, res));
    await new Promise<void>((resolve) => this.server?.listen(0, "127.0.0.1", resolve));
    const { port } = this.server.address() as AddressInfo;
    this.url = `http://127.0.0.1:${port}`;
    return this;
  }

  async stop(): Promise<void> {
    this.changed();
    const server = this.server;
    this.server = null;
    if (!server) return;
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }

  // ------------------------------------------------------------------ test controls

  /** The next `count` requests (any endpoint) answer `status` with problem `code`. */
  failNext(count = 1, status = 503, code = "GOVERNANCE_UNAVAILABLE"): void {
    for (let i = 0; i < count; i++) this.failures.push([status, code]);
  }

  /** Every issued token is refused once with AUTH_TOKEN_EXPIRED. */
  expireTokens(): void {
    this.expireTokensOnce = true;
  }

  approve(actionId: string): void {
    this.update(actionId, (action) => {
      const approval = action.approval as Json;
      approval["approvals_received"] = Number(approval["approvals_received"]) + 1;
      if (Number(approval["approvals_received"]) >= Number(approval["required_approvals"])) {
        approval["status"] = "approved";
        action.status = "approved";
        if (action.auto_execute && action["enforcement_mode"] === "gateway") this.execute(action);
      }
    });
  }

  reject(actionId: string, reason = "not now"): void {
    this.update(actionId, (action) => {
      Object.assign(action.approval as Json, { status: "rejected", reason });
      Object.assign(action, { status: "rejected", reason_code: "APPROVAL_REJECTED" });
    });
  }

  expire(actionId: string): void {
    this.update(actionId, (action) => {
      (action.approval as Json)["status"] = "expired";
      Object.assign(action, { status: "rejected", reason_code: "APPROVAL_EXPIRED" });
    });
  }

  suspend(): void {
    this.agentStatus = "suspended";
  }

  resume(): void {
    this.agentStatus = "active";
  }

  engageGlobal(): void {
    this.globalStop = true;
  }

  releaseGlobal(): void {
    this.globalStop = false;
  }

  /** Resolves with the first action waiting for approval (polls). */
  async pendingAction(timeoutMs = 5000): Promise<string> {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      for (const action of this.actions.values()) if (action.status === "pending_approval") return action.action_id;
      await new Promise((r) => setTimeout(r, 10));
    }
    throw new Error("no action is waiting for approval");
  }

  // ------------------------------------------------------------------ behaviour

  private update(actionId: string, change: (action: Record_) => void): void {
    const action = this.actions.get(actionId);
    if (!action) throw new Error(`unknown action ${actionId}`);
    change(action);
    this.changed();
  }

  private changed(): void {
    for (const wake of this.waiters) wake();
    this.waiters.clear();
  }

  private execute(action: Record_): void {
    const ok = this.executionStatus === "succeeded";
    action.status = ok ? "succeeded" : "failed";
    const codes: Record<string, string> = {
      failed: "EXECUTION_FAILED",
      timeout: "EXECUTION_TIMEOUT",
      rejected: "GATEWAY_REJECTED",
    };
    action["reason_code"] = ok ? null : (codes[this.executionStatus] ?? "EXECUTION_FAILED");
    action["result"] = {
      source: "gateway",
      status: ok ? "succeeded" : "failed",
      started_at: now(),
      finished_at: now(),
      duration_ms: 1,
      ...this.gatewayResult,
    };
  }

  private propose(body: Json): [number, Json] {
    const key = typeof body["idempotency_key"] === "string" ? body["idempotency_key"] : null;
    const existingId = key ? this.idempotency.get(key) : undefined;
    const existing = existingId ? this.actions.get(existingId) : undefined;
    if (existing) return [existing.status === "pending_approval" ? 202 : 200, this.public(existing)];
    const action = body["action"];
    if (!action || typeof action !== "object" || (action as Json)["schema_version"] !== "1.0") {
      return [422, problem(422, "VALIDATION_ERROR", "invalid action envelope")];
    }
    this.proposals.push(body);
    const actionId = fakeId("act", this.ids++);
    const record: Record_ = {
      action_id: actionId,
      status: "proposed",
      reason_code: null,
      action_hash: `sha256:${"0".repeat(64)}`,
      enforcement_mode: String(body["enforcement"] ?? "gateway"),
      received_at: now(),
      decision: null,
      approval: null,
      result: null,
      auto_execute: Boolean(body["auto_execute_on_approval"]),
      payload: action as Json,
    };
    this.actions.set(actionId, record);
    if (key) this.idempotency.set(key, actionId);
    if (this.globalStop || this.agentStatus !== "active") {
      const code = this.globalStop ? "KILL_SWITCH_ACTIVE" : "AGENT_SUSPENDED";
      Object.assign(record, { status: "blocked", reason_code: code });
      return [403, { ...problem(403, code, "stopped"), action_id: actionId }];
    }
    const verdict = this.decide(action as Json);
    const table: Record<string, [string, string, string | null]> = {
      allow: ["allow", "LOW", null],
      approval: ["require_approval", "MEDIUM", null],
      flagged: ["require_flagged_approval", "HIGH", null],
      deny: ["deny", "PROHIBITED", "POLICY_DENIED"],
      prohibited_pattern: ["deny", "PROHIBITED", "PROHIBITED_PATTERN"],
      no_permission: ["deny", "PROHIBITED", "NO_PERMISSION"],
    };
    const [outcome, category, reason] = table[verdict] ?? ["deny", "PROHIBITED", "GOVERNANCE_ERROR"];
    record["decision"] = {
      outcome,
      category,
      risk_score: ({ LOW: 10, MEDIUM: 45, HIGH: 80 } as Record<string, number>)[category] ?? 100,
      reason_code: reason,
      message: `mock decision: ${verdict}`,
      matched_rules: [],
    };
    if (outcome === "deny") {
      Object.assign(record, { status: "blocked", reason_code: reason });
    } else if (outcome === "allow") {
      record.status = "approved";
      if (record["enforcement_mode"] === "gateway") this.execute(record);
    } else {
      record.status = "pending_approval";
      record.approval = {
        approval_id: fakeId("apr", this.ids++),
        status: "pending",
        flagged: outcome === "require_flagged_approval",
        required_approvals: 1,
        approvals_received: 0,
        expires_at: now(),
        reason: null,
      };
    }
    return [record.status === "pending_approval" ? 202 : 200, this.public(record)];
  }

  private public(record: Record_): Json {
    const { auto_execute: _a, payload: _p, ...rest } = record;
    void _a;
    void _p;
    return rest;
  }

  private async route(method: string, url: URL, auth: string, body: Json): Promise<[number, unknown]> {
    const path = url.pathname;
    this.requests.push([method, path]);
    const failure = this.failures.shift();
    if (failure) return [failure[0], problem(failure[0], failure[1], "injected failure")];
    if (method === "POST" && path === "/v1/auth/token") {
      if (auth !== `Bearer ${this.apiKey}`) return [401, problem(401, "AUTH_INVALID_CREDENTIALS", "bad API key")];
      if (this.agentStatus === "deactivated") return [403, problem(403, "AGENT_DEACTIVATED", "deactivated")];
      const token = `tok-${this.ids++}`;
      this.tokens.add(token);
      return [200, { access_token: token, token_type: "Bearer", expires_in: this.tokenTtl, agent_id: this.agentId }];
    }
    const token = auth.replace(/^Bearer /, "");
    if (this.expireTokensOnce && this.tokens.has(token)) {
      this.tokens.delete(token);
      if (this.tokens.size === 0) this.expireTokensOnce = false;
      return [401, problem(401, "AUTH_TOKEN_EXPIRED", "token expired")];
    }
    if (!this.tokens.has(token)) return [401, problem(401, "AUTH_INVALID_CREDENTIALS", "unknown token")];
    if (method === "GET" && path === "/v1/agents/me") {
      if (this.agentStatus !== "active" && !this.globalStop) return [403, problem(403, "AGENT_SUSPENDED", "suspended")];
      return [200, {
        agent_id: this.agentId, name: "mock-agent", status: this.agentStatus,
        enforcement_mode: "gateway", global_kill_switch_engaged: this.globalStop, roles: [],
      }];
    }
    if (method === "POST" && path === "/v1/actions") return this.propose(body);
    const match = /^\/v1\/actions\/(act_[0-9A-Z]{26})(\/execute|\/cancel|\/result)?$/.exec(path);
    const action = match?.[1] ? this.actions.get(match[1]) : undefined;
    if (!match || !action) return [404, problem(404, "NOT_FOUND", "not found")];
    const verb = match[2];
    if (method === "GET" && verb === undefined) {
      const wait = Math.min(30, Number(url.searchParams.get("wait_seconds") ?? 0));
      const before = action.status;
      if (wait > 0 && (before === "pending_approval" || before === "executing")) {
        await new Promise<void>((resolve) => {
          const timer = setTimeout(resolve, wait * 1000);
          this.waiters.add(() => {
            clearTimeout(timer);
            resolve();
          });
        });
      }
      return [200, this.public(action)];
    }
    if (verb === "/execute") {
      if (this.agentStatus !== "active" || this.globalStop) return [403, problem(403, "AGENT_SUSPENDED", "suspended")];
      if (action.status === "approved" && action["enforcement_mode"] === "gateway") this.execute(action);
      else if (!["succeeded", "failed", "executing"].includes(action.status)) {
        return [409, problem(409, "ACTION_NOT_EXECUTABLE", action.status)];
      }
    } else if (verb === "/cancel") {
      if (["pending_approval", "approved", "proposed"].includes(action.status)) {
        Object.assign(action, { status: "cancelled", reason_code: "CANCELLED_BY_AGENT" });
      }
    } else if (verb === "/result") {
      if (action.status !== "approved" || action["enforcement_mode"] !== "advisory") {
        return [409, problem(409, "ACTION_NOT_EXECUTABLE", action.status)];
      }
      this.reports.push({ action_id: action.action_id, ...body });
      action.status = body["status"] === "succeeded" ? "succeeded" : "failed";
      action["result"] = { source: "agent", ...body };
    }
    this.changed();
    return [200, this.public(action)];
  }

  private async handle(req: IncomingMessage, res: ServerResponse): Promise<void> {
    const chunks: Buffer[] = [];
    for await (const chunk of req) chunks.push(chunk as Buffer);
    let body: Json;
    try {
      body = chunks.length ? (JSON.parse(Buffer.concat(chunks).toString()) as Json) : {};
    } catch {
      body = {};
    }
    const url = new URL(req.url ?? "/", "http://mock");
    const [status, payload] = await this.route(req.method ?? "GET", url, req.headers.authorization ?? "", body);
    const type = status >= 400 ? "application/problem+json" : "application/json";
    res.writeHead(status, { "Content-Type": type, "X-Request-ID": "req_mock" });
    res.end(JSON.stringify(payload));
  }
}

function problem(status: number, code: string, detail: string): Json {
  return {
    type: `https://reinly.dev/errors/${code.toLowerCase().replaceAll("_", "-")}`,
    title: code,
    status,
    code,
    detail,
    request_id: "req_mock",
  };
}
