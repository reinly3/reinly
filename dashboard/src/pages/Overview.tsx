import { Link, useNavigate } from "react-router-dom";

import { useActions, useAgents, useApprovals, useOverview } from "../api/queries";
import { DecisionPath, PathLegend } from "../components/DecisionPath";
import { RiskBadge, type Category } from "../components/RiskBadge";
import { Empty, ErrorState, Loading, QueryView } from "../components/States";
import { StatusText } from "../components/StatusText";
import { ACTION_LABELS } from "../lib/resources";
import { formatPercent, formatTime, formatUsd, relative } from "../lib/format";

export function Ledger() {
  const overview = useOverview();
  if (overview.isPending) return <Loading label="Loading today's numbers…" />;
  if (overview.error || !overview.data) return <ErrorState error={overview.error} onRetry={() => void overview.refetch()} />;
  const m = overview.data;
  const executed = m.succeeded_today + m.failed_today;
  return (
    <div className="ledger" aria-label="Today">
      <div>
        <b>{m.active_agents}</b>
        <span>Active agents</span>
      </div>
      <div>
        <b>{m.actions_today}</b>
        <span>Actions today</span>
      </div>
      <div>
        <b>
          {m.succeeded_today} / {m.failed_today}
        </b>
        <span>Succeeded / failed</span>
      </div>
      <div>
        <b>{formatPercent(m.success_rate)}</b>
        <span>{executed ? "Success rate" : "Success rate (nothing ran yet)"}</span>
      </div>
      <div className={m.pending_approvals ? "attention" : undefined}>
        <b>{m.pending_approvals}</b>
        <span>Pending approvals</span>
      </div>
      <div>
        <b>{m.cost_today_usd === null ? "—" : formatUsd(m.cost_today_usd)}</b>
        <span>
          <Link to="/costs">{m.cost_today_usd === null ? "Cost today (none reported)" : "Cost today"}</Link>
        </span>
      </div>
    </div>
  );
}

export function RiskToday() {
  const overview = useOverview();
  const counts = overview.data?.category_counts_today;
  if (!counts) return null;
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  const order: Category[] = ["LOW", "MEDIUM", "HIGH", "PROHIBITED"];
  const colour: Record<Category, string> = {
    LOW: "var(--risk-low-border)",
    MEDIUM: "var(--risk-medium-border)",
    HIGH: "var(--risk-high-border)",
    PROHIBITED: "var(--risk-prohibited-bg)",
  };
  return (
    <div className="panel">
      <h2>Risk today</h2>
      {total === 0 ? (
        <p className="muted">No decisions yet today.</p>
      ) : (
        <>
          <div className="distribution" aria-hidden="true">
            {order.map((c) => (counts[c] ? <span key={c} style={{ width: `${(counts[c] / total) * 100}%`, background: colour[c] }} /> : null))}
          </div>
          <div className="dist-legend">
            {order.map((c) => (
              <div key={c} style={{ display: "contents" }}>
                <RiskBadge category={c} />
                <span />
                <span className="mono">{counts[c]}</span>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

export function OverviewPage() {
  const navigate = useNavigate();
  const approvals = useApprovals("pending");
  const latest = useActions({}, 8);
  const agents = useAgents();
  return (
    <>
      <div className="page-head">
        <h1>Overview</h1>
      </div>
      <Ledger />
      <div className="cols">
        <div>
          <div className="panel">
            <h2>Waiting for you</h2>
            <QueryView query={approvals} isEmpty={(d) => d.items.length === 0} empty="Nothing is waiting for approval.">
              {(data) => (
                <div className="table-wrap" tabIndex={0}>
                  <table>
                    <thead>
                      <tr>
                        <th>Agent</th>
                        <th>Action</th>
                        <th>Risk</th>
                        <th>Expires</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.items.slice(0, 5).map((a) => (
                        <tr key={a.approval_id} className="clickable" onClick={() => navigate(`/approvals/${a.approval_id}`)}>
                          <td>{a.agent_name}</td>
                          <td>
                            <Link to={`/approvals/${a.approval_id}`} onClick={(e) => e.stopPropagation()}>
                              {ACTION_LABELS[a.type] ?? a.type}
                            </Link>{" "}
                            <span className="mono muted">{a.resource}</span>
                          </td>
                          <td>
                            <RiskBadge category={a.category} score={a.risk_score} />
                          </td>
                          <td className="muted">{relative(a.expires_at)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </QueryView>
          </div>
          <div className="panel">
            <div className="page-head" style={{ marginBottom: "var(--space-2)" }}>
              <h2 style={{ margin: 0 }}>Latest actions</h2>
              <Link to="/activity">See all activity</Link>
            </div>
            <QueryView query={latest} isEmpty={(d) => d.items.length === 0} empty="No actions yet. They appear here as agents propose them.">
              {(data) => (
                <>
                  <div className="table-wrap" tabIndex={0}>
                    <table>
                      <thead>
                        <tr>
                          <th>Time</th>
                          <th>Agent</th>
                          <th>Action</th>
                          <th>Risk</th>
                          <th>Path</th>
                          <th>Status</th>
                        </tr>
                      </thead>
                      <tbody>
                        {data.items.map((a) => (
                          <tr key={a.action_id} className="clickable" onClick={() => navigate(`/activity/${a.action_id}`)}>
                            <td className="mono">{formatTime(a.received_at)}</td>
                            <td>{a.agent_name}</td>
                            <td>
                              <code>{a.type}</code>
                            </td>
                            <td>
                              <RiskBadge category={a.category} score={a.risk_score} />
                            </td>
                            <td>
                              <DecisionPath status={a.status} reason_code={a.reason_code} approval_status={a.approval_status} />
                            </td>
                            <td>
                              <StatusText status={a.status} />
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <div style={{ marginTop: "var(--space-2)" }}>
                    <PathLegend />
                  </div>
                </>
              )}
            </QueryView>
          </div>
        </div>
        <div>
          <RiskToday />
          <div className="panel">
            <h2>Agents</h2>
            <QueryView query={agents} isEmpty={(d) => d.items.length === 0} empty={<Link to="/agents">Register your first agent</Link>}>
              {(data) =>
                data.items.length === 0 ? (
                  <Empty>No agents.</Empty>
                ) : (
                  <ul style={{ listStyle: "none", padding: 0, margin: 0 }}>
                    {data.items.slice(0, 8).map((g) => (
                      <li key={g.agent_id} style={{ display: "flex", justifyContent: "space-between", padding: "6px 0", borderBottom: "1px solid var(--color-border)" }}>
                        <Link to={`/agents/${g.agent_id}`} style={{ paddingLeft: g.depth * 16 }}>
                          {g.name}
                        </Link>
                        <span className={`status ${g.status === "active" ? "succeeded" : "failed"}`}>{g.status === "active" ? "Active" : g.status === "suspended" ? "Suspended" : "Deactivated"}</span>
                      </li>
                    ))}
                  </ul>
                )
              }
            </QueryView>
          </div>
        </div>
      </div>
    </>
  );
}
