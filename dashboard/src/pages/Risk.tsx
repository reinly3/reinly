import { Link, useNavigate } from "react-router-dom";

import { useActions, useAnomalies, useBlockedSummary, useRiskDistribution, useTopRisks } from "../api/queries";
import { DecisionPath } from "../components/DecisionPath";
import { RangePicker, useDayRange } from "../components/RangePicker";
import { RiskBadge } from "../components/RiskBadge";
import { RISK_SERIES, RiskTrendChart } from "../components/RiskTrendChart";
import { QueryView } from "../components/States";
import { formatCount, formatDateTime, formatTime, REASON_LABEL } from "../lib/format";

/** Risk monitoring (16.1-16.4): distribution over time, top risks, blocked explorer, anomalies. */
export function RiskPage() {
  const [range, setRange] = useDayRange(30);
  const risk = useRiskDistribution(range);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Risk monitoring</h1>
          <p className="muted" style={{ margin: 0 }}>
            How risky agent actions have been, who and what they involve, and what was stopped.
          </p>
        </div>
      </div>
      <RangePicker range={range} onChange={setRange} idPrefix="r" />
      <Anomalies />
      <div className="panel">
        <h2>Actions per day by risk</h2>
        <QueryView query={risk}>
          {(r) => {
            const totals = Object.fromEntries(RISK_SERIES.map((c) => [c, r.days.reduce((n, d) => n + d[c], 0)]));
            return (
              <>
                <div className="ledger" aria-label="Totals for the range" style={{ gridTemplateColumns: "repeat(4, minmax(0, 1fr))" }}>
                  {RISK_SERIES.map((c) => (
                    <div key={c}>
                      <b>{formatCount(totals[c] ?? 0)}</b>
                      <span>
                        <RiskBadge category={c} />
                      </span>
                    </div>
                  ))}
                </div>
                <RiskTrendChart days={r.days} />
                {r.rollup_refreshed_at && (
                  <p className="muted" style={{ fontSize: "var(--text-xs)" }}>
                    Earlier days as of {formatDateTime(r.rollup_refreshed_at)}; today is live.
                  </p>
                )}
              </>
            );
          }}
        </QueryView>
      </div>
      <div className="grid-2">
        <TopRisks range={range} />
        <Blocked range={range} />
      </div>
      <RecentBlocked />
    </>
  );
}

function Anomalies() {
  const anomalies = useAnomalies();
  if (!anomalies.data || anomalies.data.data.length === 0) return null;
  return (
    <div className="panel" role="region" aria-label="Unusual activity">
      <h2>Unusual activity in the last {anomalies.data.window_minutes} minutes</h2>
      <ul className="plain">
        {anomalies.data.data.map((a) => (
          <li key={`${a.agent_id}-${a.kind}`} className="flag-banner" style={{ marginBottom: "var(--space-2)" }}>
            <Link to={`/agents/${a.agent_id}`}>{a.name}</Link>: {a.kind === "rate" ? "busier than usual" : "riskier than usual"} ({a.detail}).{" "}
            <Link to={`/activity?agent=${a.agent_id}`}>See its actions</Link>
          </li>
        ))}
      </ul>
    </div>
  );
}

function TopRisks({ range }: { range: { from: string; to: string } }) {
  const top = useTopRisks(range);
  return (
    <div className="panel">
      <h2>Riskiest agents and targets</h2>
      <QueryView query={top} isEmpty={(t) => t.agents.length === 0} empty="No high-risk or prohibited actions in this range.">
        {(t) => {
          const max = Math.max(...t.agents.map((a) => a.high + a.prohibited), 1);
          return (
            <>
              <div className="table-wrap" tabIndex={0}>
                <table>
                  <caption className="visually-hidden">Agents with the most high-risk and prohibited actions</caption>
                  <thead>
                    <tr>
                      <th scope="col">Agent</th>
                      <th scope="col">High</th>
                      <th scope="col">Prohibited</th>
                      <th scope="col">Avg score</th>
                      <th scope="col">
                        <span className="visually-hidden">Share</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {t.agents.map((a) => (
                      <tr key={a.agent_id}>
                        <td>
                          <Link to={`/agents/${a.agent_id}`}>{a.name}</Link>
                        </td>
                        <td className="mono">{formatCount(a.high)}</td>
                        <td className="mono">{formatCount(a.prohibited)}</td>
                        <td className="mono">{a.avg_score}</td>
                        <td aria-hidden="true">
                          <div className="meter">
                            <span style={{ width: `${((a.high + a.prohibited) / max) * 100}%` }} />
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <h3>Targets</h3>
              <div className="table-wrap" tabIndex={0}>
                <table>
                  <caption className="visually-hidden">Targets with the most high-risk and prohibited actions</caption>
                  <thead>
                    <tr>
                      <th scope="col">Target</th>
                      <th scope="col">High</th>
                      <th scope="col">Prohibited</th>
                      <th scope="col">Agents</th>
                    </tr>
                  </thead>
                  <tbody>
                    {t.targets.map((x) => (
                      <tr key={x.resource}>
                        <td className="res mono" title={x.resource}>
                          <Link to={`/activity?q=${encodeURIComponent(x.resource)}`}>{x.resource}</Link>
                        </td>
                        <td className="mono">{formatCount(x.high)}</td>
                        <td className="mono">{formatCount(x.prohibited)}</td>
                        <td className="mono">{formatCount(x.agents)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          );
        }}
      </QueryView>
    </div>
  );
}

function Blocked({ range }: { range: { from: string; to: string } }) {
  const blocked = useBlockedSummary(range);
  return (
    <div className="panel">
      <h2>Why actions were blocked</h2>
      <QueryView query={blocked}>
        {(b) => (
          <>
            <p>
              <b>{formatCount(b.blocked)}</b> blocked in this range.{" "}
              {b.blocked > 0 && <Link to="/activity?status=blocked">Explore blocked actions</Link>}
            </p>
            {b.by_reason.length > 0 && (
              <table>
                <caption className="visually-hidden">Blocked actions by reason</caption>
                <thead>
                  <tr>
                    <th scope="col">Reason</th>
                    <th scope="col">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {b.by_reason.map((r) => (
                    <tr key={r.reason_code ?? "none"}>
                      <td>{r.reason_code ? (REASON_LABEL[r.reason_code] ?? r.reason_code) : "—"}</td>
                      <td className="mono">{formatCount(r.count)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {b.by_rule.length > 0 && (
              <>
                <h3>Policy rules that blocked</h3>
                <table>
                  <caption className="visually-hidden">Blocked actions by policy rule</caption>
                  <thead>
                    <tr>
                      <th scope="col">Policy</th>
                      <th scope="col">Rule</th>
                      <th scope="col">Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {b.by_rule.map((r) => (
                      <tr key={`${r.policy}/${r.rule_id}`}>
                        <td>{r.policy}</td>
                        <td>
                          <code>{r.rule_id}</code>
                        </td>
                        <td className="mono">{formatCount(r.count)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            )}
            <h3>Flagged approvals</h3>
            {Object.keys(b.flagged_approvals).length === 0 ? (
              <p className="muted">No flagged (high-risk) approvals in this range.</p>
            ) : (
              <p>
                {Object.entries(b.flagged_approvals)
                  .map(([status, n]) => `${formatCount(n)} ${status === "consumed" ? "approved and run" : status}`)
                  .join(", ")}
                .
              </p>
            )}
          </>
        )}
      </QueryView>
    </div>
  );
}

function RecentBlocked() {
  const navigate = useNavigate();
  const blocked = useActions({ status: ["blocked"] }, 10);
  return (
    <div className="panel">
      <h2>Recently blocked</h2>
      <QueryView query={blocked} isEmpty={(d) => d.items.length === 0} empty="Nothing has been blocked.">
        {(data) => (
          <div className="table-wrap" tabIndex={0}>
            <table>
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Agent</th>
                  <th>Action</th>
                  <th>Why</th>
                  <th>Path</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((a) => (
                  <tr key={a.action_id} className="clickable" onClick={() => navigate(`/activity/${a.action_id}`)}>
                    <td className="mono">{formatTime(a.received_at)}</td>
                    <td>{a.agent_name}</td>
                    <td>
                      <code>{a.type}</code> <span className="mono muted">{a.resource}</span>
                    </td>
                    <td>{a.reason_code ? (REASON_LABEL[a.reason_code] ?? a.reason_code) : "—"}</td>
                    <td>
                      <DecisionPath status={a.status} reason_code={a.reason_code} approval_status={a.approval_status} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </QueryView>
    </div>
  );
}
