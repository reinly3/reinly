import { memo, useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { useAction, useActionPages, useAgents, type ActionStatus, type Category, type Schemas } from "../api/queries";
import { DecisionPath, PathLegend } from "../components/DecisionPath";
import { Drawer } from "../components/Overlay";
import { PayloadBlock, UntrustedBox } from "../components/Payload";
import { RiskBadge } from "../components/RiskBadge";
import { RiskExplanation } from "../components/RiskExplanation";
import { QueryView } from "../components/States";
import { StatusText } from "../components/StatusText";
import { formatDateTime, formatTime, REASON_LABEL, STATUS_LABEL } from "../lib/format";

const STATUSES: ActionStatus[] = ["pending_approval", "executing", "succeeded", "failed", "blocked", "rejected", "cancelled"];
const CATEGORIES: Category[] = ["LOW", "MEDIUM", "HIGH", "PROHIBITED"];

/** Filters live in the URL, so a filtered view can be shared or bookmarked (13.4.2). */
function useFilters() {
  const [params, setParams] = useSearchParams();
  const filters = useMemo(
    () => ({
      agent_id: params.get("agent") ?? undefined,
      status: (params.get("status") ? [params.get("status")] : []) as ActionStatus[],
      category: (params.get("risk") ? [params.get("risk")] : []) as Category[],
      q: params.get("q") ?? undefined,
    }),
    [params],
  );
  const set = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  };
  return { filters, set, params };
}

export function ActivityPage() {
  const navigate = useNavigate();
  const { actionId } = useParams();
  const { filters, set, params } = useFilters();
  const [search, setSearch] = useState(filters.q ?? "");
  const pages = useActionPages(filters);
  const items = useMemo(() => pages.data?.pages.flatMap((p) => p.items) ?? [], [pages.data]);
  const actions = { ...pages, data: pages.data ? { items } : undefined };
  const agents = useAgents();
  const suffix = params.toString() ? `?${params.toString()}` : "";

  return (
    <>
      <div className="page-head">
        <h1>Live activity</h1>
      </div>
      <form
        className="filters"
        role="search"
        onSubmit={(e) => {
          e.preventDefault();
          set("q", search.trim());
        }}
      >
        <label className="visually-hidden" htmlFor="f-agent">Agent</label>
        <select id="f-agent" value={filters.agent_id ?? ""} onChange={(e) => set("agent", e.target.value)}>
          <option value="">All agents</option>
          {agents.data?.items.map((g) => (
            <option key={g.agent_id} value={g.agent_id}>
              {g.name}
            </option>
          ))}
        </select>
        <label className="visually-hidden" htmlFor="f-risk">Risk</label>
        <select id="f-risk" value={filters.category[0] ?? ""} onChange={(e) => set("risk", e.target.value)}>
          <option value="">Any risk</option>
          {CATEGORIES.map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </select>
        <label className="visually-hidden" htmlFor="f-status">Status</label>
        <select id="f-status" value={filters.status[0] ?? ""} onChange={(e) => set("status", e.target.value)}>
          <option value="">Any status</option>
          {STATUSES.map((s) => (
            <option key={s} value={s}>
              {STATUS_LABEL[s]}
            </option>
          ))}
        </select>
        <label className="visually-hidden" htmlFor="f-q">Search resources</label>
        <input id="f-q" type="search" placeholder="Search resources" value={search} onChange={(e) => setSearch(e.target.value)} />
        <button type="submit">Search</button>
      </form>
      <QueryView
        query={actions}
        isEmpty={(d) => d.items.length === 0}
        empty={params.toString() ? "No actions match these filters." : "No actions yet. They appear here as agents propose them."}
      >
        {(data) => (
          <>
            <div className="table-wrap" tabIndex={0}>
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Agent</th>
                    <th>Type</th>
                    <th>Target</th>
                    <th>Risk</th>
                    <th>Path</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((a) => (
                    <ActivityRow key={a.action_id} action={a} suffix={suffix} onOpen={navigate} />
                  ))}
                </tbody>
              </table>
            </div>
            <div className="actions-row" style={{ justifyContent: "space-between", marginTop: "var(--space-2)" }}>
              <PathLegend />
              {pages.hasNextPage ? (
                <button type="button" onClick={() => void pages.fetchNextPage()} disabled={pages.isFetchingNextPage}>
                  {pages.isFetchingNextPage ? "Loading…" : "Load more"}
                </button>
              ) : (
                data.items.length > 50 && <span className="muted">That's everything.</span>
              )}
            </div>
          </>
        )}
      </QueryView>
      {actionId && <ActionDrawer actionId={actionId} onClose={() => navigate(`/activity${suffix}`)} />}
    </>
  );
}

type ActionRow = Schemas["ActionSummary"];

/** Memoised: a live update that adds rows doesn't re-render the rows already shown (16.11). */
const ActivityRow = memo(function ActivityRow({ action: a, suffix, onOpen }: { action: ActionRow; suffix: string; onOpen: (to: string) => void }) {
  return (
    <tr className="clickable" onClick={() => onOpen(`/activity/${a.action_id}${suffix}`)}>
      <td className="mono">{formatTime(a.received_at)}</td>
      <td>{a.agent_name}</td>
      <td>
        <Link to={`/activity/${a.action_id}${suffix}`} onClick={(e) => e.stopPropagation()}>
          <code>{a.type}</code>
        </Link>
      </td>
      <td className="res" title={a.resource}>
        {a.resource}
      </td>
      <td>
        <RiskBadge category={a.category} score={a.risk_score} />
      </td>
      <td>
        <DecisionPath status={a.status} reason_code={a.reason_code} approval_status={a.approval_status} />
      </td>
      <td className="status">
        <StatusText status={a.status} />
      </td>
    </tr>
  );
});

/** Detail drawer with a stable URL (/activity/:actionId), 13.4.3. */
export function ActionDrawer({ actionId, onClose }: { actionId: string; onClose: () => void }) {
  const action = useAction(actionId);
  return (
    <Drawer open title="Action" onClose={onClose}>
      <QueryView query={action}>
        {(a) => (
          <>
            <dl className="kv">
              <dt>Agent</dt>
              <dd>
                <Link to={`/agents/${a.agent_id}`}>{a.agent_name}</Link>
                {a.enforcement_mode === "advisory" && <span className="muted"> (advisory: not tamper-proof)</span>}
              </dd>
              <dt>Action</dt>
              <dd>
                <code>{a.type}</code> <span className="mono">{a.resource}</span>
              </dd>
              <dt>Status</dt>
              <dd>
                <StatusText status={a.status} />
                {a.reason_code && <div className="muted">{REASON_LABEL[a.reason_code] ?? a.reason_code}</div>}
              </dd>
              <dt>Risk</dt>
              <dd>
                <RiskBadge category={a.category} score={a.risk_score} />
              </dd>
              <dt>Path</dt>
              <dd>
                <DecisionPath status={a.status} reason_code={a.reason_code} approval_status={a.approval_status} />
              </dd>
              <dt>Received</dt>
              <dd>{formatDateTime(a.received_at)}</dd>
              <dt>Action hash</dt>
              <dd className="mono" style={{ wordBreak: "break-all" }}>
                {a.action_hash}
              </dd>
              {a.approval && (
                <>
                  <dt>Approval</dt>
                  <dd>
                    <Link to={`/approvals/${a.approval.approval_id}`}>{a.approval.status}</Link>
                  </dd>
                </>
              )}
            </dl>
            <PayloadBlock value={a.canonical_action} />
            <UntrustedBox context={a.context as Record<string, unknown>} />
            <RiskExplanation explanation={a.risk_explanation} matched={a.decision?.matched_rules} />
            {a.decision?.message && (
              <p>
                <span className="muted">Message to the agent: </span>
                {a.decision.message}
              </p>
            )}
            <h3>Timeline</h3>
            <ul className="timeline">
              {a.timeline.map((t, i) => (
                <li key={`${t.at}-${i}`}>
                  <span className="mono">{formatTime(t.at)}</span> <code>{t.event_type}</code>{" "}
                  <span className="muted">
                    by {t.actor_type} <span className="mono">{t.actor_id}</span>
                  </span>
                </li>
              ))}
            </ul>
          </>
        )}
      </QueryView>
    </Drawer>
  );
}
