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

const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 });

/**
 * Dollars from the API's exact decimal strings. Amounts under a cent keep 4 significant
 * digits ("$0.004590") so small agents don't all read "$0.00".
 */
export function formatUsd(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  const n = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(n)) return "—";
  if (n !== 0 && Math.abs(n) < 0.01) return `$${n.toPrecision(4).replace(/0+$/, "").replace(/\.$/, "")}`;
  return usd.format(n);
}

export function formatCount(value: number): string {
  return new Intl.NumberFormat("en-US").format(value);
}

/** YYYY-MM-DD in the browser's time zone. */
export function isoDate(date: Date): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}
