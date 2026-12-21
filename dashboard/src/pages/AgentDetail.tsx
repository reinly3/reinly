import { useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { describeError } from "../api/problem";
import { useActions, useAgent, useAgentKeys, useAgents, usePolicies, useSetRoles, type Schemas } from "../api/queries";
import { can } from "../auth/session";
import { useUser } from "../auth/SessionProvider";
import { BudgetPanel } from "../components/BudgetPanel";
import { DecisionPath } from "../components/DecisionPath";
import { RiskBadge, type Category } from "../components/RiskBadge";
import { QueryView } from "../components/States";
import { StatusText } from "../components/StatusText";
import { useToast } from "../components/Toast";
import { formatDateTime, formatTime } from "../lib/format";
import { AgentStatus, Mode, SuspendControl } from "./Agents";

type Agent = Schemas["Agent"];
type ActionSummary = Schemas["ActionSummary"];

/** Agent detail page: identity, roles, keys, stats and history (13.3.3, 13.3.4). */
export function AgentDetailPage() {
  const { agentId = "" } = useParams();
  const agent = useAgent(agentId);
  return (
    <>
      <p style={{ margin: 0 }}>
        <Link to="/agents">Agents</Link>
      </p>
      <QueryView query={agent}>{(g) => <AgentDetail agent={g} />}</QueryView>
    </>
  );
}

const RECENT = 100;

export function statsFor(items: ActionSummary[]) {
  const by = (key: (a: ActionSummary) => string | null | undefined) =>
    items.reduce<Record<string, number>>((acc, a) => {
      const k = key(a);
      if (k) acc[k] = (acc[k] ?? 0) + 1;
      return acc;
    }, {});
  const status = by((a) => a.status);
  const succeeded = status.succeeded ?? 0;
  const failed = status.failed ?? 0;
  return {
    total: items.length,
    succeeded,
    failed,
    blocked: status.blocked ?? 0,
    waiting: status.pending_approval ?? 0,
    rejected: status.rejected ?? 0,
    successRate: succeeded + failed ? succeeded / (succeeded + failed) : null,
    categories: by((a) => a.category) as Partial<Record<Category, number>>,
  };
}

function AgentDetail({ agent: g }: { agent: Agent }) {
  const user = useUser();
  const history = useActions({ agent_id: g.agent_id }, RECENT);
  const all = useAgents();
  const children = (all.data?.items ?? []).filter((a) => a.parent_id === g.agent_id);
  const stats = useMemo(() => statsFor(history.data?.items ?? []), [history.data]);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{g.name}</h1>
          <div className="mono muted">{g.agent_id}</div>
        </div>
        {can.manageAgents(user.role) && g.status !== "deactivated" && <SuspendControl agent={g} />}
      </div>

      <div className="ledger" aria-label={`Last ${RECENT} actions`} style={{ gridTemplateColumns: "repeat(5, minmax(0, 1fr))" }}>
        <div>
          <b>{stats.total}</b>
          <span>Recent actions</span>
        </div>
        <div>
          <b>
            {stats.succeeded} / {stats.failed}
          </b>
          <span>Succeeded / failed</span>
        </div>
        <div>
          <b>{stats.successRate === null ? "—" : `${(stats.successRate * 100).toFixed(1)}%`}</b>
          <span>Success rate</span>
        </div>
        <div>
          <b>{stats.blocked + stats.rejected}</b>
          <span>Blocked or rejected</span>
        </div>
        <div className={stats.waiting ? "attention" : undefined}>
          <b>{stats.waiting}</b>
          <span>Waiting for approval</span>
        </div>
      </div>
      <p className="muted" style={{ marginTop: "calc(-1 * var(--space-3))" }}>
        Counts cover the last {RECENT} actions.
      </p>

      <div className="cols">
        <div>
          <div className="panel">
            <h2>History</h2>
            <QueryView query={history} isEmpty={(d) => d.items.length === 0} empty="No actions yet.">
              {(data) => (
                <div className="table-wrap" tabIndex={0}>
                  <table>
                    <thead>
                      <tr>
                        <th>Time</th>
                        <th>Action</th>
                        <th>Risk</th>
                        <th>Path</th>
                        <th>Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.items.map((a) => (
                        <tr key={a.action_id}>
                          <td className="mono">{formatTime(a.received_at)}</td>
                          <td>
                            <Link to={`/activity/${a.action_id}`}>
                              <code>{a.type}</code>
                            </Link>{" "}
                            <span className="mono muted">{a.resource}</span>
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
              )}
            </QueryView>
          </div>
        </div>
        <div>
          <div className="panel">
            <h2>Identity</h2>
            <dl className="kv">
              <dt>Status</dt>
              <dd>
                <AgentStatus agent={g} />
                {g.status_reason && <div className="muted">{g.status_reason}</div>}
              </dd>
              <dt>Mode</dt>
              <dd>
                <Mode agent={g} />
              </dd>
              <dt>Parent</dt>
              <dd>{g.parent_id ? <Link to={`/agents/${g.parent_id}`} className="mono">{g.parent_id}</Link> : "None (top level)"}</dd>
              <dt>Child agents</dt>
              <dd>
                {children.length
                  ? children.map((c, i) => (
                      <span key={c.agent_id}>
                        {i > 0 && ", "}
                        <Link to={`/agents/${c.agent_id}`}>{c.name}</Link>
                      </span>
                    ))
                  : "None"}
              </dd>
              <dt>Framework</dt>
              <dd>{g.framework ? `${g.framework} ${g.framework_version ?? ""}` : "—"}</dd>
              <dt>Last action</dt>
              <dd>{formatDateTime(g.last_action_at)}</dd>
              <dt>Registered</dt>
              <dd>{formatDateTime((g as { created_at?: string }).created_at)}</dd>
            </dl>
          </div>
          <RolesPanel agent={g} />
          <BudgetPanel agentId={g.agent_id} />
          {(user.role === "superadmin" || user.role === "auditor") && <KeysPanel agentId={g.agent_id} />}
        </div>
      </div>
    </>
  );
}

/** View and edit the agent's roles (13.3.4). Only super admins can change them. */
function RolesPanel({ agent }: { agent: Agent }) {
  const user = useUser();
  const policies = usePolicies();
  const setRoles = useSetRoles(agent.agent_id);
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const [chosen, setChosen] = useState<string[]>(agent.roles);
  const available = (policies.data ?? []).filter((p) => p.kind === "Role").map((p) => p.name);
  const names = [...new Set([...available, ...agent.roles])].sort();
  const changed = chosen.length !== agent.roles.length || chosen.some((r) => !agent.roles.includes(r));

  return (
    <div className="panel">
      <h2>Roles</h2>
      {!editing ? (
        <>
          <p>{agent.roles.length ? agent.roles.map((r) => <code key={r} style={{ marginRight: 8 }}>{r}</code>) : <span className="muted">No roles: the agent may do nothing that needs a permission.</span>}</p>
          {setRoles.data && setRoles.data.warnings.length > 0 && (
            <ul className="flag-banner" style={{ paddingLeft: "var(--space-5)" }}>
              {setRoles.data.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          )}
          {can.manageAgents(user.role) && (
            <button
              type="button"
              onClick={() => {
                setChosen(agent.roles);
                setEditing(true);
              }}
            >
              Change roles
            </button>
          )}
        </>
      ) : (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setRoles.mutate(chosen, {
              onSuccess: () => {
                toast("Roles saved");
                setEditing(false);
              },
            });
          }}
        >
          <fieldset className="checks" style={{ flexDirection: "column" }}>
            <legend>Roles for {agent.name}</legend>
            {names.length === 0 && <span className="muted">No roles are defined yet. Add one under Policies and roles.</span>}
            {names.map((name) => (
              <label key={name}>
                <input
                  type="checkbox"
                  checked={chosen.includes(name)}
                  onChange={(e) => setChosen(e.target.checked ? [...chosen, name] : chosen.filter((r) => r !== name))}
                />
                <code>{name}</code>
                {!available.includes(name) && <span className="muted">(no longer defined)</span>}
              </label>
            ))}
          </fieldset>
          <p className="hint">The change applies to the agent's next action. Actions already waiting keep their decision.</p>
          {setRoles.error && <p className="err" role="alert">{describeError(setRoles.error)}</p>}
          <div className="actions-row">
            <button type="button" onClick={() => setEditing(false)}>
              Cancel
            </button>
            <button type="submit" className="btn-primary" disabled={!changed || setRoles.isPending}>
              Save roles
            </button>
          </div>
        </form>
      )}
    </div>
  );
}

function KeysPanel({ agentId }: { agentId: string }) {
  const keys = useAgentKeys(agentId, true);
  return (
    <div className="panel">
      <h2>API keys</h2>
      <QueryView query={keys} isEmpty={(k) => k.length === 0} empty="No keys.">
        {(list) => (
          <table className="explain">
            <thead>
              <tr>
                <th>Prefix</th>
                <th>Last used</th>
                <th>State</th>
              </tr>
            </thead>
            <tbody>
              {list.map((k) => (
                <tr key={k.key_id}>
                  <td className="mono">{k.key_prefix}…</td>
                  <td>{formatDateTime(k.last_used_at)}</td>
                  <td>
                    {k.revoked_at ? (
                      <span className="status failed">Revoked</span>
                    ) : k.expires_at && new Date(k.expires_at) < new Date() ? (
                      <span className="status cancelled">Expired</span>
                    ) : (
                      <span className="status succeeded">Active</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </QueryView>
    </div>
  );
}
