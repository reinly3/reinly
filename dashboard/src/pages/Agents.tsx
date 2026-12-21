import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { describeError } from "../api/problem";
import { useAgents, useAgentSwitch, useRegisterAgent, type Schemas } from "../api/queries";
import { Modal } from "../components/Overlay";
import { QueryView } from "../components/States";
import { useToast } from "../components/Toast";
import { can } from "../auth/session";
import { useUser } from "../auth/SessionProvider";
import { formatTime } from "../lib/format";

const NAME = /^[a-z0-9][a-z0-9_-]{0,62}$/;
type Agent = Schemas["Agent"];

export function AgentStatus({ agent }: { agent: Agent }) {
  const label = { active: "Active", suspended: "Suspended", deactivated: "Deactivated" }[agent.status];
  return <span className={`status ${agent.status === "active" ? "succeeded" : "failed"}`}>{label}</span>;
}

export function Mode({ agent }: { agent: Agent }) {
  return agent.enforcement_mode === "gateway" ? (
    <span>Gateway</span>
  ) : (
    <span>
      Advisory <span className="muted">(not tamper-proof)</span>
    </span>
  );
}

export function AgentsPage() {
  const navigate = useNavigate();
  const user = useUser();
  const agents = useAgents();
  const [registering, setRegistering] = useState(false);
  return (
    <>
      <div className="page-head">
        <h1>Agents</h1>
        {can.manageAgents(user.role) && (
          <button type="button" className="btn-primary" onClick={() => setRegistering(true)}>
            Register an agent
          </button>
        )}
      </div>
      <QueryView query={agents} isEmpty={(d) => d.items.length === 0} empty="No agents yet. Register one to get an API key for the SDK.">
        {(data) => (
          <div className="table-wrap" tabIndex={0}>
            <table>
              <thead>
                <tr>
                  <th>Agent</th>
                  <th>Status</th>
                  <th>Mode</th>
                  <th>Roles</th>
                  <th>Last action</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((g) => (
                  <tr key={g.agent_id} className="clickable" onClick={() => navigate(`/agents/${g.agent_id}`)}>
                    <td>
                      {g.depth > 0 && <span className="muted">{"  ".repeat(g.depth - 1)}└ </span>}
                      <Link to={`/agents/${g.agent_id}`} onClick={(e) => e.stopPropagation()}>
                        <strong>{g.name}</strong>
                      </Link>
                      <div className="mono muted">{g.agent_id}</div>
                    </td>
                    <td>
                      <AgentStatus agent={g} />
                      {g.status_reason && <div className="muted">{g.status_reason}</div>}
                    </td>
                    <td>
                      <Mode agent={g} />
                    </td>
                    <td>{g.roles.length ? g.roles.join(", ") : <span className="muted">None</span>}</td>
                    <td className="mono">{g.last_action_at ? formatTime(g.last_action_at) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </QueryView>
      {registering && <RegisterModal onClose={() => setRegistering(false)} />}
    </>
  );
}

/** Suspend or resume one agent, with a required reason (13.7.1, US-KILL-01). */
export function SuspendControl({ agent }: { agent: Agent }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const change = useAgentSwitch(agent.agent_id);
  const toast = useToast();
  const suspending = agent.status === "active";
  const verb = suspending ? `Suspend ${agent.name}` : `Resume ${agent.name}`;
  const close = () => {
    setOpen(false);
    setReason("");
    change.reset();
  };
  return (
    <>
      <button type="button" className={suspending ? "btn-danger-quiet" : undefined} onClick={() => setOpen(true)}>
        {verb}
      </button>
      <Modal open={open} danger={suspending} title={verb} onClose={close}>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            change.mutate(
              { action: suspending ? "suspend" : "resume", reason: reason.trim() },
              {
                onSuccess: () => {
                  toast(suspending ? "Suspended" : "Resumed");
                  close();
                },
              },
            );
          }}
        >
          <p>
            {suspending
              ? "The agent and its child agents are refused from now on, its running gateway actions are cancelled where possible, and its pending approvals are cancelled."
              : "The agent can propose actions again. Child agents suspended with it are resumed too."}
          </p>
          <div className="field">
            <label htmlFor="switch-reason">Reason (recorded in the audit log)</label>
            <textarea id="switch-reason" rows={2} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} />
          </div>
          {change.error && (
            <p className="err" role="alert">
              {describeError(change.error)}
            </p>
          )}
          <div className="actions-row">
            <button type="button" onClick={close}>
              Cancel
            </button>
            <button type="submit" className={suspending ? "btn-danger" : "btn-primary"} disabled={reason.trim().length < 3 || change.isPending}>
              {verb}
            </button>
          </div>
        </form>
      </Modal>
    </>
  );
}

/** Register an agent; the API key is shown exactly once (13.3.2, US-AUTH-01). */
function RegisterModal({ onClose }: { onClose: () => void }) {
  const register = useRegisterAgent();
  const [name, setName] = useState("");
  const [mode, setMode] = useState<"gateway" | "advisory">("gateway");
  const [roles, setRoles] = useState("");
  const [created, setCreated] = useState<Schemas["AgentCreated"] | null>(null);
  const [copied, setCopied] = useState(false);
  const nameOk = NAME.test(name);

  if (created) {
    return (
      <Modal open title="Copy the API key now" onClose={onClose}>
        <p>
          This is the only time Reinly shows the key for <strong>{created.agent.name}</strong>. Store it in your secret manager; if
          it's lost, create a new key and revoke this one.
        </p>
        <div className="secret">
          <code aria-label="API key">{created.api_key.api_key}</code>
          <button
            type="button"
            onClick={() => void navigator.clipboard?.writeText(created.api_key.api_key).then(() => setCopied(true))}
          >
            {copied ? "Copied" : "Copy"}
          </button>
        </div>
        <div className="actions-row">
          <button type="button" className="btn-primary" onClick={onClose}>
            I've stored the key
          </button>
        </div>
      </Modal>
    );
  }

  return (
    <Modal open title="Register an agent" onClose={onClose}>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!nameOk) return;
          const roleList = roles.split(",").map((r) => r.trim()).filter(Boolean);
          register.mutate(
            { name, enforcement_mode: mode, max_advisory_category: "MEDIUM", roles: roleList },
            { onSuccess: (data) => setCreated(data) },
          );
        }}
      >
        <div className="field">
          <label htmlFor="agent-name">Name</label>
          <input id="agent-name" value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" aria-describedby="agent-name-hint" />
          <div className={name && !nameOk ? "err" : "hint"} id="agent-name-hint">
            Lowercase letters, digits, dashes and underscores, for example <code>release-bot</code>.
          </div>
        </div>
        <div className="field">
          <label htmlFor="agent-mode">Enforcement mode</label>
          <select id="agent-mode" value={mode} onChange={(e) => setMode(e.target.value as "gateway" | "advisory")}>
            <option value="gateway">Gateway: Reinly runs approved actions (tamper-proof)</option>
            <option value="advisory">Advisory: the agent runs actions itself (not tamper-proof)</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor="agent-roles">Roles</label>
          <input id="agent-roles" value={roles} onChange={(e) => setRoles(e.target.value)} placeholder="developer, read-only" />
          <div className="hint">Comma-separated. Roles are defined under Policies and roles.</div>
        </div>
        {register.error && (
          <p className="err" role="alert">
            {describeError(register.error)}
          </p>
        )}
        <div className="actions-row">
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn-primary" disabled={!nameOk || register.isPending}>
            Register agent
          </button>
        </div>
      </form>
    </Modal>
  );
}
