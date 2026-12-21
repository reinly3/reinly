/**
 * The Reinly client. One per agent process.
 *
 *     import { Reinly, actions } from "@reinly/sdk";
 *     const reinly = Reinly.fromEnv();
 *     const done = await reinly.run(actions.terminal({ argv: ["npm", "test"] }));   // gateway
 *     const safeDelete = reinly.governed((path: string) => actions.fileDelete("ws", path),
 *                                        async (path: string) => fs.rm(path), { mode: "advisory" });
 *
 * Fail closed: if Reinly can't decide, the call is not made and `GovernanceUnavailable` is
 * thrown. There is no fail-open setting.
 */

import { type Action, withContext } from "./actions.js";
import { type Enforcement, type ReinlyConfig, type ReinlyOptions, makeConfig, optionsFromEnv } from "./config.js";
import {
  AgentSuspended,
  ApprovalTimeout,
  ExecutionError,
  ExecutionFailed,
  ExecutionTimeout,
  GovernanceUnavailable,
  KillSwitchActive,
  fromStatus,
} from "./errors.js";
import { type ActionStatus, isWaiting, parseStatus } from "./models.js";
import { Transport, isRecord } from "./transport.js";
import { VERSION } from "./version.js";

export const MAX_WAIT_SECONDS = 30;

export type ResultStatus = "succeeded" | "failed";

export interface ReportOptions {
  startedAt: string;
  finishedAt?: string;
  summary?: string;
  errorMessage?: string;
  exitCode?: number;
  httpStatus?: number;
  rowsAffected?: number;
}

export interface WaitOptions {
  /** Seconds to wait locally (default: `approvalTimeoutSeconds`). */
  timeout?: number;
  onUpdate?: (status: ActionStatus) => void;
}

/** Return the status if the action is authorised or done; throw otherwise. */
export function raiseForOutcome(status: ActionStatus): ActionStatus {
  if (status.status === "approved" || status.status === "succeeded" || status.status === "executing") {
    return status;
  }
  if (status.status === "failed") {
    const error = fromStatus(status.raw);
    if (error instanceof ExecutionError) throw error;
    throw new ExecutionFailed(error.message, { code: status.reasonCode, actionId: status.actionId, payload: status.raw });
  }
  if (status.status === "blocked" || status.status === "rejected" || status.status === "cancelled") {
    throw fromStatus(status.raw);
  }
  if (status.status === "pending_approval") {
    throw new ApprovalTimeout("still waiting for approval when the local wait ended", {
      code: "APPROVAL_WAIT_TIMEOUT",
      actionId: status.actionId,
      payload: status.raw,
    });
  }
  throw new GovernanceUnavailable(`unexpected action status '${status.status}'; the governed call was not made`, {
    actionId: status.actionId,
    payload: status.raw,
  });
}

const nowIso = () => new Date().toISOString();

export class Reinly {
  readonly config: ReinlyConfig;
  readonly transport: Transport;
  private stoppedLocally: "suspended" | "global" | null = null;
  private watcher: ReturnType<typeof setInterval> | null = null;

  constructor(options: ReinlyOptions) {
    this.config = makeConfig(options);
    this.transport = new Transport(this.config);
  }

  /** Settings from `REINLY_BASE_URL`, `REINLY_API_KEY`, `REINLY_ENV`, `REINLY_ENFORCEMENT`. */
  static fromEnv(overrides: Partial<ReinlyOptions> = {}): Reinly {
    return new Reinly(optionsFromEnv(process.env, overrides));
  }

  // ------------------------------------------------------------------ low level

  /** Send an action. Resolves with its status; governance outcomes are not errors here. */
  async propose(
    action: Action,
    options: { enforcement?: Enforcement; waitSeconds?: number; autoExecuteOnApproval?: boolean; idempotencyKey?: string } = {},
  ): Promise<ActionStatus> {
    this.checkLocalStop();
    const waitSeconds = Math.max(0, Math.min(MAX_WAIT_SECONDS, options.waitSeconds ?? MAX_WAIT_SECONDS));
    const withSdk = withContext(action, {
      sdk_version: `reinly-typescript/${VERSION}`,
      framework: action.context["framework"] ?? this.config.framework,
      framework_version: action.context["framework_version"] ?? this.config.frameworkVersion,
    });
    const response = await this.transport.request("POST", "/v1/actions", {
      body: {
        action: withSdk,
        enforcement: options.enforcement ?? this.config.enforcement,
        wait_seconds: waitSeconds,
        auto_execute_on_approval: options.autoExecuteOnApproval ?? false,
        // Always sent, so a retried proposal is the same proposal (no duplicates).
        idempotency_key: options.idempotencyKey ?? crypto.randomUUID().replaceAll("-", ""),
      },
      idempotent: true,
      extraTimeout: waitSeconds,
    });
    return parseStatus(response.body);
  }

  async get(actionId: string, waitSeconds = 0): Promise<ActionStatus> {
    const seconds = Math.max(0, Math.min(MAX_WAIT_SECONDS, Math.floor(waitSeconds)));
    const response = await this.transport.request("GET", `/v1/actions/${encodeURIComponent(actionId)}`, {
      params: { wait_seconds: seconds },
      extraTimeout: seconds,
    });
    return parseStatus(response.body);
  }

  /** Long-poll until the action is authorised or finished. */
  async wait(action: ActionStatus | string, options: WaitOptions = {}): Promise<ActionStatus> {
    let status = typeof action === "string" ? await this.get(action) : action;
    const deadline = Date.now() + (options.timeout ?? this.config.approvalTimeoutSeconds) * 1000;
    while (isWaiting(status)) {
      const remaining = (deadline - Date.now()) / 1000;
      if (remaining <= 0) break;
      status = await this.get(status.actionId, Math.min(MAX_WAIT_SECONDS, Math.max(1, remaining)));
      options.onUpdate?.(status);
    }
    return status;
  }

  async execute(actionId: string): Promise<ActionStatus> {
    const response = await this.transport.request("POST", `/v1/actions/${encodeURIComponent(actionId)}/execute`, {
      body: { wait_seconds: MAX_WAIT_SECONDS },
      idempotent: true,
      extraTimeout: MAX_WAIT_SECONDS,
    });
    return parseStatus(response.body);
  }

  async cancel(actionId: string): Promise<ActionStatus> {
    const response = await this.transport.request("POST", `/v1/actions/${encodeURIComponent(actionId)}/cancel`, {
      idempotent: true,
    });
    return parseStatus(response.body);
  }

  /** Advisory mode: tell Reinly how the action the agent ran went. */
  async report(actionId: string, status: ResultStatus, options: ReportOptions): Promise<ActionStatus> {
    const body: Record<string, unknown> = {
      status,
      started_at: options.startedAt,
      finished_at: options.finishedAt ?? nowIso(),
    };
    const extra: [string, string | number | undefined][] = [
      ["summary", options.summary],
      ["error_message", options.errorMessage],
      ["exit_code", options.exitCode],
      ["http_status", options.httpStatus],
      ["rows_affected", options.rowsAffected],
    ];
    for (const [key, value] of extra) {
      if (value !== undefined) body[key] = typeof value === "string" ? value.slice(0, 4000) : value;
    }
    const response = await this.transport.request("POST", `/v1/actions/${encodeURIComponent(actionId)}/result`, {
      body,
      idempotent: false,
    });
    return parseStatus(response.body);
  }

  /** This agent's identity, status and the global kill switch. */
  async me(): Promise<Record<string, unknown>> {
    const response = await this.transport.request("GET", "/v1/agents/me");
    return isRecord(response.body) ? response.body : {};
  }

  // ------------------------------------------------------------------ high level

  /** Propose and wait. Resolves with an authorised (or, with the gateway, finished) status. */
  async authorize(
    action: Action,
    options: WaitOptions & { enforcement?: Enforcement; autoExecuteOnApproval?: boolean } = {},
  ): Promise<ActionStatus> {
    const proposeOptions: { enforcement?: Enforcement; autoExecuteOnApproval?: boolean } = {};
    if (options.enforcement) proposeOptions.enforcement = options.enforcement;
    if (options.autoExecuteOnApproval) proposeOptions.autoExecuteOnApproval = true;
    const status = await this.propose(action, proposeOptions);
    options.onUpdate?.(status);
    return raiseForOutcome(await this.wait(status, options));
  }

  /** Gateway mode end to end: authorise, execute, return the finished status. */
  async run(action: Action, options: WaitOptions = {}): Promise<ActionStatus> {
    let status = await this.authorize(action, { ...options, enforcement: "gateway" });
    if (status.status === "approved") status = await this.execute(status.actionId);
    if (status.status === "executing") {
      status = await this.wait(status, options);
      if (status.status === "executing") {
        throw new ExecutionTimeout("still executing when the local wait ended", {
          actionId: status.actionId,
          payload: status.raw,
        });
      }
    }
    return raiseForOutcome(status);
  }

  /**
   * Advisory mode for a block of code: authorise, run `body`, report the outcome.
   * `body` gets a handle to add a summary or counts to the report.
   */
  async section<T>(
    action: Action,
    body: (section: Section) => Promise<T> | T,
    options: WaitOptions = {},
  ): Promise<T> {
    const status = await this.authorize(action, { ...options, enforcement: "advisory" });
    const section: Section = { status, startedAt: nowIso() };
    let result: T;
    try {
      result = await body(section);
    } catch (error) {
      const message = error instanceof Error ? `${error.name}: ${error.message}` : `Error: ${String(error)}`;
      await this.reportQuietly(section, "failed", message);
      throw error;
    }
    await this.reportQuietly(section, "succeeded");
    return result;
  }

  /**
   * Wrap a function so every call is governed. `build` turns the call's arguments into the
   * action. Gateway mode never runs `fn` (the gateway does); advisory mode runs it after
   * approval and reports the outcome.
   */
  governed<A extends unknown[], R>(
    build: (...args: A) => Action,
    fn: (...args: A) => Promise<R> | R,
    options: WaitOptions & { mode?: Enforcement; name?: string } = {},
  ): (...args: A) => Promise<R | ActionStatus> {
    const name = options.name ?? (fn.name || "tool");
    return async (...args: A) => {
      const action = withContext(build(...args), { tool_name: name });
      if ((options.mode ?? this.config.enforcement) === "gateway") return this.run(action, options);
      return this.section(action, async (section) => {
        const result = await fn(...args);
        section.summary ??= `${name} completed`;
        return result;
      }, options);
    };
  }

  // ------------------------------------------------------------------ kill switch

  /** Poll `/v1/agents/me`; once stopped, calls fail locally at once (the server enforces anyway). */
  watchKillSwitch(intervalSeconds = 5): void {
    if (this.watcher) return;
    const check = async () => {
      try {
        const me = await this.me();
        this.stoppedLocally = me["global_kill_switch_engaged"] ? "global" : me["status"] === "active" ? null : "suspended";
      } catch (error) {
        if (error instanceof KillSwitchActive) this.stoppedLocally = "global";
        else if (error instanceof AgentSuspended) this.stoppedLocally = "suspended";
      }
    };
    this.watcher = setInterval(() => void check(), intervalSeconds * 1000);
    this.watcher.unref();
    void check();
  }

  close(): void {
    if (this.watcher) clearInterval(this.watcher);
    this.watcher = null;
  }

  private checkLocalStop(): void {
    if (this.stoppedLocally === "global") {
      throw new KillSwitchActive("all agents are stopped (kill switch); the call was not made", { code: "KILL_SWITCH_ACTIVE" });
    }
    if (this.stoppedLocally === "suspended") {
      throw new AgentSuspended("this agent is suspended; the call was not made", { code: "AGENT_SUSPENDED" });
    }
  }

  private async reportQuietly(section: Section, status: ResultStatus, errorMessage?: string): Promise<void> {
    const options: ReportOptions = { startedAt: section.startedAt };
    if (section.summary !== undefined) options.summary = section.summary;
    if (section.exitCode !== undefined) options.exitCode = section.exitCode;
    if (section.httpStatus !== undefined) options.httpStatus = section.httpStatus;
    if (section.rowsAffected !== undefined) options.rowsAffected = section.rowsAffected;
    if (errorMessage !== undefined) options.errorMessage = errorMessage;
    try {
      await this.report(section.status.actionId, status, options);
    } catch (error) {
      if (!(error instanceof GovernanceUnavailable)) throw error; // work done; the server reaps later
    }
  }
}

export interface Section {
  readonly status: ActionStatus;
  readonly startedAt: string;
  summary?: string;
  exitCode?: number;
  httpStatus?: number;
  rowsAffected?: number;
}
