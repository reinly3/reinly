import { useState } from "react";
import { Link } from "react-router-dom";

import { authorisedFetch } from "../api/client";
import { describeError, problemFrom } from "../api/problem";
import { useAddPrice, useCostSummary, usePricing, useStarterPrices, type CostRange } from "../api/queries";
import { can } from "../auth/session";
import { useSession, useUser } from "../auth/SessionProvider";
import { CostChart, fillDays } from "../components/CostChart";
import { QueryView } from "../components/States";
import { useToast } from "../components/Toast";
import { formatCount, formatDateTime, formatUsd, isoDate } from "../lib/format";

const PRESETS: [string, number][] = [
  ["Last 7 days", 7],
  ["Last 30 days", 30],
  ["Last 90 days", 90],
];

function lastDays(n: number): CostRange {
  const to = new Date();
  const from = new Date();
  from.setDate(to.getDate() - (n - 1));
  return { from: isoDate(from), to: isoDate(to) };
}

/** Cost monitoring (15.8, 15.10) and model pricing (15.3). */
export function CostsPage() {
  const user = useUser();
  const [range, setRange] = useState<CostRange>(lastDays(30));
  const summary = useCostSummary(range);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Costs</h1>
          <p className="muted" style={{ margin: 0 }}>
            LLM spend reported by agents through the SDK, and by the gateway for governed calls to LLM APIs.
          </p>
        </div>
      </div>
      <div className="filters" role="group" aria-label="Date range">
        {PRESETS.map(([label, n]) => {
          const preset = lastDays(n);
          const on = preset.from === range.from && preset.to === range.to;
          return (
            <button key={n} type="button" aria-pressed={on} className={on ? "btn-primary" : undefined} onClick={() => setRange(preset)}>
              {label}
            </button>
          );
        })}
        <label htmlFor="c-from" style={{ alignSelf: "center", margin: 0 }}>From</label>
        <input id="c-from" type="date" value={range.from} max={range.to} onChange={(e) => e.target.value && setRange({ ...range, from: e.target.value })} />
        <label htmlFor="c-to" style={{ alignSelf: "center", margin: 0 }}>to</label>
        <input id="c-to" type="date" value={range.to} min={range.from} onChange={(e) => e.target.value && setRange({ ...range, to: e.target.value })} />
        {can.readAudit(user.role) && <ExportButton range={range} />}
      </div>
      <QueryView query={summary}>
        {(s) => (
          <>
            <div className="ledger" aria-label="Totals for the range" style={{ gridTemplateColumns: "repeat(4, minmax(0, 1fr))" }}>
              <div>
                <b>{formatUsd(s.total_usd)}</b>
                <span>Total cost</span>
              </div>
              <div>
                <b>{formatCount(s.input_tokens)}</b>
                <span>Input tokens</span>
              </div>
              <div>
                <b>{formatCount(s.output_tokens)}</b>
                <span>Output tokens</span>
              </div>
              <div className={s.unpriced_records ? "attention" : undefined}>
                <b>{formatCount(s.unpriced_records)}</b>
                <span>{s.unpriced_records ? <a href="#pricing">Records without a price</a> : "Records without a price"}</span>
              </div>
            </div>
            {s.unpriced_records > 0 && (
              <p className="flag-banner">
                {s.unpriced_records === 1 ? "1 usage record has" : `${formatCount(s.unpriced_records)} usage records have`} no matching
                model price, so the totals leave {s.unpriced_records === 1 ? "it" : "them"} out. Add the price below and{" "}
                {s.unpriced_records === 1 ? "it is" : "they are"} priced automatically.
              </p>
            )}
            <div className="panel">
              <h2>Cost per day</h2>
              {s.records === 0 ? (
                <p className="muted">No usage reported in this range. Agents report it with the SDK (`client.usage.record(...)` or the LangChain `UsageCallback`).</p>
              ) : (
                <CostChart days={fillDays(range.from, range.to, s.by_day)} />
              )}
            </div>
            <div className="cols">
              <div className="panel">
                <h2>By agent</h2>
                {s.by_agent.length === 0 ? (
                  <p className="muted">Nothing yet.</p>
                ) : (
                  <div className="table-wrap" tabIndex={0}>
                    <table>
                      <thead>
                        <tr>
                          <th>Agent</th>
                          <th>Cost</th>
                          <th>Share</th>
                          <th>Tokens</th>
                        </tr>
                      </thead>
                      <tbody>
                        {s.by_agent.map((a) => (
                          <tr key={a.agent_id}>
                            <td>
                              <Link to={`/agents/${a.agent_id}`}>{a.name}</Link>
                              {a.unpriced_records > 0 && <span className="muted"> ({a.unpriced_records} unpriced)</span>}
                            </td>
                            <td className="mono">{formatUsd(a.cost_usd)}</td>
                            <td className="mono">{Number(s.total_usd) > 0 ? `${((Number(a.cost_usd) / Number(s.total_usd)) * 100).toFixed(1)}%` : "—"}</td>
                            <td className="mono">{formatCount(a.input_tokens + a.output_tokens)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
              <div className="panel">
                <h2>By model</h2>
                {s.by_model.length === 0 ? (
                  <p className="muted">Nothing yet.</p>
                ) : (
                  <table className="explain">
                    <tbody>
                      {s.by_model.map((m) => (
                        <tr key={`${m.provider}/${m.model}`}>
                          <td>
                            <code>{m.provider}/{m.model}</code>
                            {m.unpriced_records > 0 && <span className="muted"> (no price)</span>}
                          </td>
                          <td className="mono">{formatUsd(m.cost_usd)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          </>
        )}
      </QueryView>
      <Pricing />
    </>
  );
}

function ExportButton({ range }: { range: CostRange }) {
  const { session } = useSession();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const download = async () => {
    setBusy(true);
    setError(null);
    try {
      const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
      const query = new URLSearchParams({ from: range.from, to: range.to, tz });
      const response = await authorisedFetch(session)(new Request(new URL(`/v1/costs/export?${query}`, window.location.origin)));
      if (!response.ok) throw await problemFrom(response);
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `reinly-costs-${range.from}-to-${range.to}.csv`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(describeError(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <button type="button" onClick={() => void download()} disabled={busy}>
        {busy ? "Exporting…" : "Export CSV"}
      </button>
      {error && <span className="err" role="alert">{error}</span>}
    </>
  );
}

function Pricing() {
  const user = useUser();
  const pricing = usePricing();
  const starter = useStarterPrices();
  const add = useAddPrice();
  const toast = useToast();
  const editable = can.manageAgents(user.role);
  const [form, setForm] = useState({ provider: "", model: "", input: "", output: "", note: "" });
  const money = /^\d{1,6}(\.\d{1,6})?$/;
  const ready = form.provider.trim() && form.model.trim() && money.test(form.input) && money.test(form.output);

  return (
    <div className="panel" id="pricing">
      <div className="page-head" style={{ marginBottom: "var(--space-2)" }}>
        <h2 style={{ margin: 0 }}>Model prices</h2>
        {editable && (
          <button type="button" disabled={starter.isPending} onClick={() => starter.mutate(undefined, { onSuccess: () => toast("Starter prices added") })}>
            Add starter prices
          </button>
        )}
      </div>
      <p className="muted">
        USD per million tokens. A new price is a new row from its start time, so past usage keeps the price it had. Check
        prices against the provider: they change.
        {pricing.data && ` Starter prices are as listed by the providers on ${pricing.data.starter_prices_as_of}.`}
      </p>
      {starter.error && <p className="err" role="alert">{describeError(starter.error)}</p>}
      <QueryView query={pricing} isEmpty={(p) => p.items.length === 0} empty="No prices yet. Usage is stored unpriced until you add one.">
        {(p) => (
          <div className="table-wrap" tabIndex={0}>
            <table>
              <thead>
                <tr>
                  <th>Provider / model</th>
                  <th>Input</th>
                  <th>Output</th>
                  <th>From</th>
                  <th>Note</th>
                </tr>
              </thead>
              <tbody>
                {p.items.map((row) => (
                  <tr key={row.pricing_id} className={row.current ? undefined : "muted"}>
                    <td>
                      <code>
                        {row.provider}/{row.model}
                      </code>
                      {!row.current && <span className="muted"> (earlier or later price)</span>}
                    </td>
                    <td className="mono">${Number(row.input_per_mtok).toFixed(2)}</td>
                    <td className="mono">${Number(row.output_per_mtok).toFixed(2)}</td>
                    <td>{formatDateTime(row.effective_from)}</td>
                    <td style={{ whiteSpace: "normal", maxWidth: 320 }}>{row.change_note ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </QueryView>
      {editable && (
        <form
          style={{ marginTop: "var(--space-4)" }}
          onSubmit={(e) => {
            e.preventDefault();
            if (!ready) return;
            add.mutate(
              {
                provider: form.provider.trim(),
                model: form.model.trim(),
                input_per_mtok: form.input,
                output_per_mtok: form.output,
                ...(form.note.trim() ? { change_note: form.note.trim() } : {}),
              },
              {
                onSuccess: () => {
                  toast("Price added");
                  setForm({ provider: "", model: "", input: "", output: "", note: "" });
                },
              },
            );
          }}
        >
          <h3>Add a price</h3>
          <div className="grid-4">
            <div className="field">
              <label htmlFor="p-provider">Provider</label>
              <input id="p-provider" value={form.provider} placeholder="openai" onChange={(e) => setForm({ ...form, provider: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="p-model">Model</label>
              <input id="p-model" value={form.model} placeholder="gpt-5.4" onChange={(e) => setForm({ ...form, model: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="p-in">Input, $ per 1M tokens</label>
              <input id="p-in" inputMode="decimal" value={form.input} onChange={(e) => setForm({ ...form, input: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="p-out">Output, $ per 1M tokens</label>
              <input id="p-out" inputMode="decimal" value={form.output} onChange={(e) => setForm({ ...form, output: e.target.value })} />
            </div>
          </div>
          <div className="field">
            <label htmlFor="p-note">Note (where the price comes from)</label>
            <input id="p-note" value={form.note} maxLength={1000} onChange={(e) => setForm({ ...form, note: e.target.value })} />
          </div>
          <p className="hint">A model name also covers its dated versions: a price for <code>gpt-5.4</code> applies to <code>gpt-5.4-2026-03-01</code> unless that has its own.</p>
          {add.error && <p className="err" role="alert">{describeError(add.error)}</p>}
          <div className="actions-row" style={{ justifyContent: "flex-start" }}>
            <button type="submit" className="btn-primary" disabled={!ready || add.isPending}>
              Add price
            </button>
          </div>
        </form>
      )}
    </div>
  );
}

export function NotFoundPage() {
  return (
    <>
      <h1>Page not found</h1>
      <p className="muted">Check the address, or use the menu to go back to a section.</p>
    </>
  );
}
