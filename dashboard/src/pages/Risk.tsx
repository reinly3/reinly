import { useNavigate } from "react-router-dom";

import { useActions } from "../api/queries";
import { DecisionPath } from "../components/DecisionPath";
import { RiskBadge } from "../components/RiskBadge";
import { QueryView } from "../components/States";
import { formatTime, REASON_LABEL } from "../lib/format";
import { RiskToday } from "./Overview";

/** Basic risk view (13.7.3): today's distribution, recent HIGH and blocked actions. */
export function RiskPage() {
  const navigate = useNavigate();
  const blocked = useActions({ status: ["blocked"] }, 20);
  const high = useActions({ category: ["HIGH"] }, 20);
  return (
    <>
      <div className="page-head">
        <h1>Risk monitoring</h1>
      </div>
      <div className="cols">
        <div>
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
                          <td>{a.reason_code ? REASON_LABEL[a.reason_code] ?? a.reason_code : "—"}</td>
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
          <div className="panel">
            <h2>Recent high-risk actions</h2>
            <QueryView query={high} isEmpty={(d) => d.items.length === 0} empty="No high-risk actions.">
              {(data) => (
                <div className="table-wrap" tabIndex={0}>
                  <table>
                    <thead>
                      <tr>
                        <th>Time</th>
                        <th>Agent</th>
                        <th>Action</th>
                        <th>Risk</th>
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
                          <td>
                            <RiskBadge category={a.category} score={a.risk_score} />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </QueryView>
          </div>
        </div>
        <div>
          <RiskToday />
          <p className="muted">Trends over time and the riskiest targets arrive with the analytics work (Phase 16).</p>
        </div>
      </div>
    </>
  );
}
