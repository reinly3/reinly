import { useState } from "react";

import { describeError } from "../api/problem";
import { useAgentBudget, useDeleteBudget, useSetBudget } from "../api/queries";
import { can } from "../auth/session";
import { useUser } from "../auth/SessionProvider";
import { formatUsd } from "../lib/format";
import { QueryView } from "./States";
import { useToast } from "./Toast";

function Meter({ label, spent, limit }: { label: string; spent: string; limit: string | null }) {
  if (limit === null) return null;
  const share = Math.min(1, Number(spent) / Number(limit));
  const over = Number(spent) >= Number(limit);
  return (
    <div style={{ marginBottom: "var(--space-3)" }}>
      <div style={{ display: "flex", justifyContent: "space-between" }}>
        <span>{label}</span>
        <span className="mono">
          {formatUsd(spent)} of {formatUsd(limit)}
        </span>
      </div>
      <div className="meter" role="meter" aria-label={`${label} spent`} aria-valuemin={0} aria-valuemax={Number(limit)} aria-valuenow={Number(spent)}>
        <span style={{ width: `${share * 100}%` }} className={over ? "over" : undefined} />
      </div>
    </div>
  );
}

/** Per-agent budget with alert threshold and optional auto-suspend (15.7). */
export function BudgetPanel({ agentId }: { agentId: string }) {
  const user = useUser();
  const budget = useAgentBudget(agentId);
  const [editing, setEditing] = useState(false);
  const editable = can.manageAgents(user.role);
  return (
    <div className="panel">
      <h2>Budget</h2>
      <QueryView query={budget}>
        {(b) =>
          editing ? (
            <BudgetForm agentId={agentId} current={b} onDone={() => setEditing(false)} />
          ) : b === null ? (
            <>
              <p className="muted">No budget. Spending is tracked but not limited.</p>
              {editable && (
                <button type="button" onClick={() => setEditing(true)}>
                  Set a budget
                </button>
              )}
            </>
          ) : (
            <>
              <Meter label="Today (UTC)" spent={b.spent_today_usd} limit={b.daily_usd} />
              <Meter label="This month (UTC)" spent={b.spent_this_month_usd} limit={b.monthly_usd} />
              <p className="muted">
                Alert at {b.alert_percent}%.{" "}
                {b.auto_suspend ? "The agent is suspended automatically when a limit is reached." : "Reaching a limit only alerts."}
              </p>
              {editable && (
                <button type="button" onClick={() => setEditing(true)}>
                  Change budget
                </button>
              )}
            </>
          )
        }
      </QueryView>
    </div>
  );
}

type Current = NonNullable<ReturnType<typeof useAgentBudget>["data"]>;

function BudgetForm({ agentId, current, onDone }: { agentId: string; current: Current | null; onDone: () => void }) {
  const save = useSetBudget(agentId);
  const remove = useDeleteBudget(agentId);
  const toast = useToast();
  const [daily, setDaily] = useState(current?.daily_usd ?? "");
  const [monthly, setMonthly] = useState(current?.monthly_usd ?? "");
  const [alert, setAlert] = useState(current?.alert_percent ?? 80);
  const [autoSuspend, setAutoSuspend] = useState(current?.auto_suspend ?? false);
  const money = /^\d{1,7}(\.\d{1,2})?$/;
  const dailyOk = daily === "" || (money.test(daily) && Number(daily) > 0);
  const monthlyOk = monthly === "" || (money.test(monthly) && Number(monthly) > 0);
  const ready = dailyOk && monthlyOk && (daily !== "" || monthly !== "") && alert >= 1 && alert <= 100;

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        if (!ready) return;
        save.mutate(
          { daily_usd: daily || null, monthly_usd: monthly || null, alert_percent: alert, auto_suspend: autoSuspend },
          {
            onSuccess: () => {
              toast("Budget saved");
              onDone();
            },
          },
        );
      }}
    >
      <div className="grid-2">
        <div className="field">
          <label htmlFor="b-daily">Daily limit, $ (UTC day)</label>
          <input id="b-daily" inputMode="decimal" value={daily} onChange={(e) => setDaily(e.target.value)} aria-invalid={!dailyOk} />
        </div>
        <div className="field">
          <label htmlFor="b-monthly">Monthly limit, $</label>
          <input id="b-monthly" inputMode="decimal" value={monthly} onChange={(e) => setMonthly(e.target.value)} aria-invalid={!monthlyOk} />
        </div>
      </div>
      <div className="field">
        <label htmlFor="b-alert">Alert when this share of a limit is spent (%)</label>
        <input id="b-alert" type="number" min={1} max={100} value={alert} onChange={(e) => setAlert(Number(e.target.value))} />
      </div>
      <label className="inline">
        <input type="checkbox" checked={autoSuspend} onChange={(e) => setAutoSuspend(e.target.checked)} /> Suspend the agent (and its
        child agents) when a limit is reached
      </label>
      <p className="hint">Alerts go to the dashboard, the audit log and the notification webhook, once per period.</p>
      {(save.error || remove.error) && <p className="err" role="alert">{describeError(save.error ?? remove.error)}</p>}
      <div className="actions-row">
        {current && (
          <button
            type="button"
            className="btn-danger-quiet"
            onClick={() =>
              remove.mutate(undefined, {
                onSuccess: () => {
                  toast("Budget removed");
                  onDone();
                },
              })
            }
          >
            Remove budget
          </button>
        )}
        <button type="button" onClick={onDone}>
          Cancel
        </button>
        <button type="submit" className="btn-primary" disabled={!ready || save.isPending}>
          Save budget
        </button>
      </div>
    </form>
  );
}
