/**
 * The decision path (design system §1): seven stages, showing where an action went and where
 * it stopped. logged → kill switch → policy → risk → decision → human → executed.
 */
export const STAGES = ["logged", "kill switch", "policy", "risk", "decision", "human", "executed"] as const;
export type Dot = "ok" | "wait" | "stop" | "fail" | "skip";

export interface PathInput {
  status: string;
  reason_code?: string | null;
  approval_status?: string | null;
}

const KILL = new Set(["KILL_SWITCH_ACTIVE", "AGENT_SUSPENDED"]);
const POLICY = new Set(["POLICY_DENIED", "PROHIBITED_PATTERN", "NO_PERMISSION"]);

export function pathFor({ status, reason_code, approval_status }: PathInput): Dot[] {
  const human: Dot = approval_status ? "ok" : "skip";
  switch (status) {
    case "proposed":
    case "evaluating":
      return ["ok", "wait", "skip", "skip", "skip", "skip", "skip"];
    case "pending_approval":
      return ["ok", "ok", "ok", "ok", "ok", "wait", "skip"];
    case "approved":
      return ["ok", "ok", "ok", "ok", "ok", "ok", "wait"];
    case "rejected":
      return ["ok", "ok", "ok", "ok", "ok", "stop", "skip"];
    case "blocked":
      if (reason_code && KILL.has(reason_code)) return ["ok", "stop", "skip", "skip", "skip", "skip", "skip"];
      if (reason_code && POLICY.has(reason_code)) return ["ok", "ok", "stop", "ok", "ok", "skip", "skip"];
      return ["ok", "ok", "ok", "ok", "stop", "skip", "skip"];
    case "executing":
      return ["ok", "ok", "ok", "ok", "ok", human, "wait"];
    case "succeeded":
      return ["ok", "ok", "ok", "ok", "ok", human, "ok"];
    case "failed":
      return ["ok", "ok", "ok", "ok", "ok", human, "fail"];
    case "cancelled":
      return ["ok", "ok", "ok", "ok", "ok", human, "stop"];
    default:
      return ["ok", "skip", "skip", "skip", "skip", "skip", "skip"];
  }
}

export function describePath(dots: Dot[]): string {
  const at = (kind: Dot) => dots.findIndex((d) => d === kind);
  const stop = at("stop");
  if (stop >= 0) return `Stopped at ${STAGES[stop]}`;
  const fail = at("fail");
  if (fail >= 0) return `Failed at ${STAGES[fail]}`;
  const wait = at("wait");
  if (wait >= 0) return `Waiting at ${STAGES[wait]}`;
  return dots[6] === "ok" ? "Went through every stage" : "In progress";
}

export function DecisionPath(props: PathInput) {
  const dots = pathFor(props);
  return (
    <span className="path" role="img" aria-label={`Decision path: ${describePath(dots)}`}>
      {dots.map((dot, i) => (
        <i key={STAGES[i]} className={dot} title={`${STAGES[i]}: ${dot}`} />
      ))}
    </span>
  );
}

export function PathLegend() {
  return (
    <div className="path-legend" aria-hidden="true">
      <span><span className="path"><i className="ok" /></span> passed</span>
      <span><span className="path"><i className="wait" /></span> waiting</span>
      <span><span className="path"><i className="stop" /></span> stopped here</span>
      <span><span className="path"><i className="fail" /></span> failed</span>
      <span><span className="path"><i className="skip" /></span> not reached</span>
    </div>
  );
}
