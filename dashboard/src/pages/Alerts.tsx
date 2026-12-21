import { useState } from "react";

import { describeError } from "../api/problem";
import {
  useAgents,
  useAlertEvents,
  useAlertRules,
  useCreateAlertRule,
  useDeleteAlertRule,
  useUpdateAlertRule,
  type AlertRule,
  type AlertRuleCreate,
} from "../api/queries";
import { can } from "../auth/session";
import { useUser } from "../auth/SessionProvider";
import { QueryView } from "../components/States";
import { useToast } from "../components/Toast";
import { formatDateTime } from "../lib/format";

type Metric = AlertRuleCreate["metric"];

export const METRIC_LABEL: Record<Metric, string> = {
  action_count: "Actions proposed",
  blocked_count: "Actions blocked",
  high_risk_count: "High-risk or prohibited actions",
  avg_risk_score: "Average risk score",
  pending_approvals: "Approvals waiting (now)",
  oldest_pending_approval_minutes: "Oldest waiting approval, minutes (now)",
  cost_usd: "LLM cost, USD",
  anomalies: "Agents with unusual activity",
};

const WINDOW_METRICS = new Set<Metric>(["action_count", "blocked_count", "high_risk_count", "avg_risk_score", "cost_usd", "anomalies"]);

export function describeRule(rule: Pick<AlertRule, "metric" | "threshold" | "window_minutes">): string {
  const label = METRIC_LABEL[rule.metric as Metric] ?? rule.metric;
  const over = WINDOW_METRICS.has(rule.metric as Metric) ? ` over ${rule.window_minutes} min` : "";
  return `${label}${over} at or above ${rule.threshold}`;
}

/** Alert rules and fired alerts (16.5). Only a super admin changes rules. */
export function AlertsPage() {
  const user = useUser();
  const rules = useAlertRules();
  const editable = can.manageAgents(user.role);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Alerts</h1>
          <p className="muted" style={{ margin: 0 }}>
            Get told when something crosses a line. Fired alerts go to the notification webhook and show up below.
          </p>
        </div>
      </div>
      <div className="panel">
        <h2>Rules</h2>
        <QueryView query={rules} isEmpty={(r) => r.data.length === 0} empty="No alert rules yet.">
          {(r) => (
            <div className="table-wrap" tabIndex={0}>
              <table>
                <thead>
                  <tr>
                    <th scope="col">Name</th>
                    <th scope="col">Fires when</th>
                    <th scope="col">Scope</th>
                    <th scope="col">Last fired</th>
                    <th scope="col">State</th>
                    {editable && (
                      <th scope="col">
                        <span className="visually-hidden">Actions</span>
                      </th>
                    )}
                  </tr>
                </thead>
                <tbody>
                  {r.data.map((rule) => (
                    <RuleRow key={rule.id} rule={rule} editable={editable} />
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </QueryView>
        {editable && <NewRule />}
      </div>
      <Fired />
    </>
  );
}

function RuleRow({ rule, editable }: { rule: AlertRule; editable: boolean }) {
  const update = useUpdateAlertRule();
  const remove = useDeleteAlertRule();
  const agents = useAgents();
  const toast = useToast();
  const agentName = rule.agent_id ? (agents.data?.items.find((a) => a.agent_id === rule.agent_id)?.name ?? rule.agent_id) : "All agents";
  return (
    <tr>
      <td>{rule.name}</td>
      <td>{describeRule(rule)}</td>
      <td>{agentName}</td>
      <td>{rule.last_fired_at ? formatDateTime(rule.last_fired_at) : "Never"}</td>
      <td>{rule.enabled ? "On" : "Off"}</td>
      {editable && (
        <td className="actions-row" style={{ justifyContent: "flex-end" }}>
          <button
            type="button"
            aria-label={`${rule.enabled ? "Turn off" : "Turn on"} ${rule.name}`}
            disabled={update.isPending}
            onClick={() => update.mutate({ id: rule.id, enabled: !rule.enabled }, { onSuccess: () => toast(rule.enabled ? "Rule turned off" : "Rule turned on") })}
          >
            {rule.enabled ? "Turn off" : "Turn on"}
          </button>
          <button
            type="button"
            className="btn-danger"
            aria-label={`Delete ${rule.name}`}
            disabled={remove.isPending}
            onClick={() => {
              if (window.confirm(`Delete the rule "${rule.name}" and its history?`)) remove.mutate(rule.id, { onSuccess: () => toast("Rule deleted") });
            }}
          >
            Delete
          </button>
        </td>
      )}
    </tr>
  );
}

const EMPTY = { name: "", metric: "blocked_count" as Metric, threshold: "", window: "60", cooldown: "60", agent: "" };

function NewRule() {
  const [form, setForm] = useState(EMPTY);
  const create = useCreateAlertRule();
  const agents = useAgents();
  const toast = useToast();
  const threshold = Number(form.threshold);
  const ready = form.name.trim() && form.threshold.trim() !== "" && Number.isFinite(threshold) && threshold > 0;
  return (
    <form
      style={{ marginTop: "var(--space-4)" }}
      onSubmit={(e) => {
        e.preventDefault();
        if (!ready) return;
        create.mutate(
          {
            name: form.name.trim(),
            metric: form.metric,
            threshold,
            window_minutes: Number(form.window),
            cooldown_minutes: Number(form.cooldown),
            enabled: true,
            ...(form.agent ? { agent_id: form.agent } : {}),
          },
          {
            onSuccess: () => {
              toast("Alert rule created");
              setForm(EMPTY);
            },
          },
        );
      }}
    >
      <h3>New rule</h3>
      <div className="grid-2">
        <div className="field">
          <label htmlFor="a-name">Name</label>
          <input id="a-name" value={form.name} maxLength={100} onChange={(e) => setForm({ ...form, name: e.target.value })} />
        </div>
        <div className="field">
          <label htmlFor="a-metric">Measure</label>
          <select id="a-metric" value={form.metric} onChange={(e) => setForm({ ...form, metric: e.target.value as Metric })}>
            {(Object.keys(METRIC_LABEL) as Metric[]).map((m) => (
              <option key={m} value={m}>
                {METRIC_LABEL[m]}
              </option>
            ))}
          </select>
        </div>
      </div>
      <div className="grid-4">
        <div className="field">
          <label htmlFor="a-threshold">Fire at or above</label>
          <input id="a-threshold" inputMode="decimal" value={form.threshold} onChange={(e) => setForm({ ...form, threshold: e.target.value })} />
        </div>
        <div className="field">
          <label htmlFor="a-window">Over the last (minutes)</label>
          <input id="a-window" type="number" min={5} max={10080} value={form.window} onChange={(e) => setForm({ ...form, window: e.target.value })} />
        </div>
        <div className="field">
          <label htmlFor="a-cooldown">Then wait (minutes)</label>
          <input id="a-cooldown" type="number" min={5} max={10080} value={form.cooldown} onChange={(e) => setForm({ ...form, cooldown: e.target.value })} />
        </div>
        <div className="field">
          <label htmlFor="a-agent">Agent</label>
          <select id="a-agent" value={form.agent} onChange={(e) => setForm({ ...form, agent: e.target.value })}>
            <option value="">All agents</option>
            {agents.data?.items.map((g) => (
              <option key={g.agent_id} value={g.agent_id}>
                {g.name}
              </option>
            ))}
          </select>
        </div>
      </div>
      {create.error && (
        <p className="err" role="alert">
          {describeError(create.error)}
        </p>
      )}
      <div className="actions-row" style={{ justifyContent: "flex-start" }}>
        <button type="submit" className="btn-primary" disabled={!ready || create.isPending}>
          Create rule
        </button>
      </div>
    </form>
  );
}

function Fired() {
  const events = useAlertEvents();
  return (
    <div className="panel">
      <h2>Fired alerts</h2>
      <QueryView query={events} isEmpty={(e) => e.data.length === 0} empty="No alert has fired yet.">
        {(e) => (
          <div className="table-wrap" tabIndex={0}>
            <table>
              <thead>
                <tr>
                  <th scope="col">When</th>
                  <th scope="col">Rule</th>
                  <th scope="col">Value</th>
                  <th scope="col">Threshold</th>
                  <th scope="col">Sent</th>
                </tr>
              </thead>
              <tbody>
                {e.data.map((ev) => (
                  <tr key={ev.id}>
                    <td>{formatDateTime(ev.fired_at)}</td>
                    <td>{ev.rule_name}</td>
                    <td className="mono">{ev.value}</td>
                    <td className="mono">{ev.threshold}</td>
                    <td>{ev.notified_at ? formatDateTime(ev.notified_at) : <span className="muted">Not yet</span>}</td>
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
