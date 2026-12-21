/** API responses as small typed objects (parsed leniently: `raw` keeps everything). */

import { isRecord } from "./transport.js";

export const TERMINAL = new Set(["rejected", "blocked", "succeeded", "failed", "cancelled"]);
export const WAITING = new Set(["proposed", "evaluating", "pending_approval", "executing"]);

export interface Decision {
  outcome: string;
  category: string;
  riskScore: number;
  reasonCode: string | null;
  message: string | null;
  matchedRules: Record<string, unknown>[];
}

export interface ApprovalSummary {
  approvalId: string;
  status: string;
  flagged: boolean;
  requiredApprovals: number;
  approvalsReceived: number;
  expiresAt: string;
  reason: string | null;
}

export interface ActionStatus {
  actionId: string;
  status: string;
  reasonCode: string | null;
  actionHash: string;
  enforcementMode: string;
  decision: Decision | null;
  approval: ApprovalSummary | null;
  result: Record<string, unknown> | null;
  raw: Record<string, unknown>;
}

const text = (value: unknown): string | null => (typeof value === "string" ? value : null);

export function parseStatus(data: unknown): ActionStatus {
  const raw = isRecord(data) ? data : {};
  const d = isRecord(raw["decision"]) ? raw["decision"] : null;
  const a = isRecord(raw["approval"]) ? raw["approval"] : null;
  return {
    actionId: String(raw["action_id"]),
    status: String(raw["status"]),
    reasonCode: text(raw["reason_code"]),
    actionHash: String(raw["action_hash"] ?? ""),
    enforcementMode: String(raw["enforcement_mode"] ?? "gateway"),
    decision: d && {
      outcome: String(d["outcome"]),
      category: String(d["category"]),
      riskScore: Number(d["risk_score"] ?? 0),
      reasonCode: text(d["reason_code"]),
      message: text(d["message"]),
      matchedRules: Array.isArray(d["matched_rules"]) ? (d["matched_rules"] as Record<string, unknown>[]) : [],
    },
    approval: a && {
      approvalId: String(a["approval_id"]),
      status: String(a["status"]),
      flagged: Boolean(a["flagged"]),
      requiredApprovals: Number(a["required_approvals"] ?? 1),
      approvalsReceived: Number(a["approvals_received"] ?? 0),
      expiresAt: String(a["expires_at"]),
      reason: text(a["reason"]),
    },
    result: isRecord(raw["result"]) ? raw["result"] : null,
    raw,
  };
}

export const isWaiting = (s: ActionStatus) => WAITING.has(s.status);
export const isTerminal = (s: ActionStatus) => TERMINAL.has(s.status);
