/**
 * Errors (mirrors the Python SDK, docs/architecture/11-errors-and-exceptions.md §4).
 *
 * - `ActionRejected` and subclasses: governance said no. The governed call was not made.
 * - `GovernanceUnavailable`: Reinly couldn't decide. The call was not made; stop the agent.
 * - `ExecutionError`: the gateway ran the action and it failed.
 */

export interface ErrorDetails {
  code?: string | null;
  actionId?: string | null;
  requestId?: string | null;
  payload?: Record<string, unknown>;
}

export class ReinlyError extends Error {
  readonly code: string | null;
  readonly actionId: string | null;
  readonly requestId: string | null;
  readonly payload: Record<string, unknown>;

  constructor(message: string, details: ErrorDetails = {}) {
    super(message);
    this.name = new.target.name;
    this.code = details.code ?? null;
    this.actionId = details.actionId ?? null;
    this.requestId = details.requestId ?? null;
    this.payload = details.payload ?? {};
  }
}

export class ConfigurationError extends ReinlyError {}
export class AuthenticationError extends ReinlyError {}
export class GovernanceUnavailable extends ReinlyError {}
export class InvalidAction extends ReinlyError {}

export class RateLimited extends ReinlyError {
  readonly retryAfter: number | null;
  constructor(message: string, details: ErrorDetails & { retryAfter?: number | null } = {}) {
    super(message, details);
    this.retryAfter = details.retryAfter ?? null;
  }
}

export class ActionRejected extends ReinlyError {}
export class ActionBlocked extends ActionRejected {}
export class AgentSuspended extends ActionRejected {}
export class KillSwitchActive extends AgentSuspended {}
export class ApprovalRejected extends ActionRejected {
  get approverReason(): string | null {
    const approval = this.payload["approval"];
    if (approval && typeof approval === "object" && "reason" in approval) {
      const reason = (approval as { reason?: unknown }).reason;
      return typeof reason === "string" ? reason : null;
    }
    return null;
  }
}
export class ApprovalTimeout extends ActionRejected {}
export class ActionCancelled extends ActionRejected {}

export class ExecutionError extends ReinlyError {
  get result(): Record<string, unknown> | null {
    const value = this.payload["result"];
    return value && typeof value === "object" ? (value as Record<string, unknown>) : null;
  }
}
export class ExecutionFailed extends ExecutionError {}
export class ExecutionTimeout extends ExecutionError {}
export class GatewayRejected extends ExecutionError {}

type ErrorClass = new (message: string, details?: ErrorDetails) => ReinlyError;

/** Problem Details `code` -> error class (HTTP errors). */
export const PROBLEM_CODES: Record<string, ErrorClass> = {
  AUTH_INVALID_CREDENTIALS: AuthenticationError,
  AUTH_TOKEN_EXPIRED: AuthenticationError,
  AUTH_MFA_REQUIRED: AuthenticationError,
  FORBIDDEN: AuthenticationError,
  AGENT_SUSPENDED: AgentSuspended,
  AGENT_DEACTIVATED: AgentSuspended,
  KILL_SWITCH_ACTIVE: KillSwitchActive,
  RATE_LIMITED: RateLimited,
  VALIDATION_ERROR: InvalidAction,
  TARGET_INVALID: InvalidAction,
  ACTION_TOO_LARGE: InvalidAction,
  GOVERNANCE_UNAVAILABLE: GovernanceUnavailable,
  INTERNAL_ERROR: GovernanceUnavailable,
};

/** Action `reason_code` -> error class (governance outcomes). */
export const REASON_CODES: Record<string, ErrorClass> = {
  POLICY_DENIED: ActionBlocked,
  PROHIBITED_PATTERN: ActionBlocked,
  NO_PERMISSION: ActionBlocked,
  GATEWAY_MODE_REQUIRED: ActionBlocked,
  GOVERNANCE_ERROR: ActionBlocked,
  AGENT_SUSPENDED: AgentSuspended,
  KILL_SWITCH_ACTIVE: KillSwitchActive,
  APPROVAL_REJECTED: ApprovalRejected,
  APPROVAL_EXPIRED: ApprovalTimeout,
  CANCELLED_BY_AGENT: ActionCancelled,
  CANCELLED_BY_KILL_SWITCH: ActionCancelled,
  EXECUTION_FAILED: ExecutionFailed,
  EXECUTOR_UNAVAILABLE: ExecutionFailed,
  EXECUTION_TIMEOUT: ExecutionTimeout,
  GATEWAY_REJECTED: GatewayRejected,
};

function str(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

export function fromProblem(
  status: number,
  problem: Record<string, unknown>,
  requestId: string | null,
): ReinlyError {
  const code = str(problem["code"]);
  const message = str(problem["detail"]) ?? str(problem["title"]) ?? `HTTP ${status}`;
  const details: ErrorDetails = {
    code,
    actionId: str(problem["action_id"]),
    requestId: requestId ?? str(problem["request_id"]),
    payload: problem,
  };
  const cls = (code && PROBLEM_CODES[code]) || (status >= 500 ? GovernanceUnavailable : ReinlyError);
  if (cls === RateLimited) {
    const retry = Number(problem["retry_after"]);
    return new RateLimited(message, { ...details, retryAfter: Number.isFinite(retry) && retry > 0 ? retry : null });
  }
  return new cls(message, details);
}

/** The error for an action that ended without running. */
export function fromStatus(status: Record<string, unknown>): ReinlyError {
  const code = str(status["reason_code"]);
  const decision = status["decision"];
  const decisionMessage =
    decision && typeof decision === "object" ? str((decision as Record<string, unknown>)["message"]) : null;
  const message = decisionMessage ?? `action ${String(status["status"])} (${code ?? "no reason"})`;
  const cls = (code && REASON_CODES[code]) || (status["status"] === "blocked" ? ActionBlocked : ReinlyError);
  return new cls(message, { code, actionId: str(status["action_id"]), payload: status });
}
