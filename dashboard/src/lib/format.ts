const time = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
const dateTime = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "medium" });

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "—" : time.format(date);
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "—" : dateTime.format(date);
}

/** "in 12 min" / "3 min ago", for expiry times. */
export function relative(iso: string, now: number = Date.now()): string {
  const diffMin = Math.round((new Date(iso).getTime() - now) / 60_000);
  if (Math.abs(diffMin) < 1) return diffMin >= 0 ? "in under a minute" : "just now";
  const unit = Math.abs(diffMin) >= 120 ? `${Math.round(Math.abs(diffMin) / 60)} h` : `${Math.abs(diffMin)} min`;
  return diffMin > 0 ? `in ${unit}` : `${unit} ago`;
}

export function formatPercent(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : `${(value * 100).toFixed(1)}%`;
}

export const STATUS_LABEL: Record<string, string> = {
  proposed: "Proposed",
  evaluating: "Evaluating",
  pending_approval: "Waiting for approval",
  approved: "Approved",
  rejected: "Rejected",
  blocked: "Blocked",
  executing: "Running",
  succeeded: "Succeeded",
  failed: "Failed",
  cancelled: "Cancelled",
};

/** Plain-language reasons (reason codes are for logs and support, not for people). */
export const REASON_LABEL: Record<string, string> = {
  POLICY_DENIED: "Denied by a policy rule",
  PROHIBITED_PATTERN: "Matched a prohibited pattern",
  NO_PERMISSION: "The agent's roles don't allow this",
  AGENT_SUSPENDED: "The agent is suspended",
  KILL_SWITCH_ACTIVE: "All agents are stopped",
  GATEWAY_MODE_REQUIRED: "Needs the execution gateway (advisory agents can't do this)",
  GOVERNANCE_ERROR: "Reinly couldn't evaluate it, so it was refused",
  APPROVAL_REJECTED: "A reviewer rejected it",
  APPROVAL_EXPIRED: "Nobody decided in time",
  CANCELLED_BY_AGENT: "The agent cancelled it",
  CANCELLED_BY_KILL_SWITCH: "Stopped by the kill switch",
  EXECUTION_FAILED: "It ran and failed",
  EXECUTION_TIMEOUT: "It ran out of time",
  EXECUTOR_UNAVAILABLE: "The gateway couldn't run it",
  GATEWAY_REJECTED: "The gateway refused it",
};
