import type { components } from "../api/schema";

type MatchedRule = components["schemas"]["MatchedRule"];

interface Group {
  group: string;
  points: number;
  cap: number;
  raw: number;
  rules: { id: string; points: number }[];
}

/** Why the score is what it is (07-risk-model.md §5) and which policy rules matched. */
export function RiskExplanation({
  explanation,
  matched,
}: {
  explanation: Record<string, unknown> | null | undefined;
  matched?: MatchedRule[];
}) {
  const base = explanation?.base as { type?: string; points?: number } | undefined;
  const groups = (Array.isArray(explanation?.groups) ? explanation.groups : []) as Group[];
  const floors = (Array.isArray(explanation?.floors) ? explanation.floors : []) as {
    rule: string;
    min_score: number;
    applied: boolean;
  }[];
  return (
    <>
      <h3>Risk breakdown</h3>
      {!explanation || explanation.available === false ? (
        <p className="muted">No risk breakdown for this action.</p>
      ) : (
        <table className="explain">
          <tbody>
            {base && (
              <tr>
                <td>
                  Base for <code>{base.type}</code>
                </td>
                <td className="mono">+{base.points}</td>
              </tr>
            )}
            {groups.flatMap((g) =>
              g.rules.map((r) => (
                <tr key={`${g.group}-${r.id}`}>
                  <td>
                    <code>{r.id}</code>
                    {g.raw > g.cap && <span className="muted"> (group {g.group} capped at {g.cap})</span>}
                  </td>
                  <td className="mono">+{r.points}</td>
                </tr>
              )),
            )}
            {floors
              .filter((f) => f.applied)
              .map((f) => (
                <tr key={`floor-${f.rule}`}>
                  <td>
                    Minimum score for <code>{f.rule}</code>
                  </td>
                  <td className="mono">≥{f.min_score}</td>
                </tr>
              ))}
            <tr>
              <th>Score</th>
              <th className="mono">{String(explanation.score ?? "—")}</th>
            </tr>
          </tbody>
        </table>
      )}
      {matched && matched.length > 0 && (
        <>
          <h3>Policy rules that matched</h3>
          <table className="explain">
            <tbody>
              {matched.map((m) => (
                <tr key={`${m.policy}-${m.rule_id}`}>
                  <td>
                    <code>{m.policy}</code> v{m.policy_version}: <code>{m.rule_id}</code>
                  </td>
                  <td>
                    {m.effect === "deny" ? "Deny" : m.effect === "require_approval" ? "Needs approval" : "Allow"}
                    {m.enforcement === "dry_run" && <span className="muted"> (dry run, not enforced)</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </>
  );
}
