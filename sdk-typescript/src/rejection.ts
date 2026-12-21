import { type ActionRejected, AgentSuspended, ApprovalRejected, ApprovalTimeout, KillSwitchActive } from "./errors.js";

/** What a model should be told when governance said no: short, factual, no retry. */
export function rejectionMessage(error: ActionRejected): string {
  if (error instanceof KillSwitchActive) {
    return "All agents have been stopped by an administrator. Stop working and do not retry.";
  }
  if (error instanceof AgentSuspended) return "This agent has been suspended by an administrator. Stop and do not retry.";
  if (error instanceof ApprovalRejected) {
    const reason = error.approverReason;
    return `A human reviewer rejected this action${reason ? `: ${reason}` : ""}. Do not retry it.`;
  }
  if (error instanceof ApprovalTimeout) return "No human approved this action in time. Do not retry it without being asked.";
  const decision = error.payload["decision"];
  const rules = decision && typeof decision === "object" ? (decision as Record<string, unknown>)["matched_rules"] : null;
  const first = Array.isArray(rules) ? (rules[0] as Record<string, unknown> | undefined) : undefined;
  const rule = first && typeof first["rule_id"] === "string" ? ` policy '${first["rule_id"]}'` : "";
  return `Blocked by governance${rule} (${error.code ?? "denied"}). Do not retry this action.`;
}
