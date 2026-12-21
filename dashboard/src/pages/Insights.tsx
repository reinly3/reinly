import { useState } from "react";

import { authorisedFetch } from "../api/client";
import { describeError, problemFrom } from "../api/problem";
import { useApprovalStats, usePolicyEffectiveness, useRiskTuning, type DayRange } from "../api/queries";
import { useSession } from "../auth/SessionProvider";
import { RangePicker, useDayRange } from "../components/RangePicker";
import { RiskBadge } from "../components/RiskBadge";
import { QueryView } from "../components/States";
import { formatCount, formatDateTime, formatPercent } from "../lib/format";

function minutes(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  if (value < 1) return "under a minute";
  if (value < 90) return `${Math.round(value)} min`;
  return `${(value / 60).toFixed(1)} h`;
}

/** Approval analytics, policy effectiveness, tuning suggestions and the weekly report (16.6-16.9). */
export function InsightsPage() {
  const [range, setRange] = useDayRange(30);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Insights</h1>
          <p className="muted" style={{ margin: 0 }}>
            How reviewers respond, which rules do the work, and where the risk weights may need a look.
          </p>
        </div>
        <WeeklyReport />
      </div>
      <RangePicker range={range} onChange={setRange} idPrefix="i" />
      <Approvals range={range} />
      <div className="grid-2">
        <Policies range={range} />
        <Tuning range={range} />
      </div>
    </>
  );
}

function Approvals({ range }: { range: DayRange }) {
  const stats = useApprovalStats(range);
  return (
    <div className="panel">
      <h2>Approvals</h2>
      <QueryView query={stats} isEmpty={(s) => s.total === 0} empty="No approvals were requested in this range.">
        {(s) => (
          <>
            <div className="ledger" aria-label="Approval totals" style={{ gridTemplateColumns: "repeat(5, minmax(0, 1fr))" }}>
              <div>
                <b>{formatCount(s.total)}</b>
                <span>Requested</span>
              </div>
              <div>
                <b>{formatPercent(s.approve_rate)}</b>
                <span>Approved (of decided)</span>
              </div>
              <div>
                <b>{minutes(s.response_minutes.p50)}</b>
                <span>Median response</span>
              </div>
              <div>
                <b>{minutes(s.response_minutes.p90)}</b>
                <span>90th percentile response</span>
              </div>
              <div className={s.expired ? "attention" : undefined}>
                <b>{formatCount(s.expired)}</b>
                <span>Expired unanswered</span>
              </div>
            </div>
            <div className="grid-2">
              <div className="table-wrap" tabIndex={0}>
                <table>
                  <caption>By risk</caption>
                  <thead>
                    <tr>
                      <th scope="col">Risk</th>
                      <th scope="col">Approved</th>
                      <th scope="col">Rejected</th>
                      <th scope="col">Expired</th>
                    </tr>
                  </thead>
                  <tbody>
                    {s.by_category.map((c) => (
                      <tr key={`${c.category}-${c.flagged}`}>
                        <td>
                          <RiskBadge category={c.category} />
                        </td>
                        <td className="mono">{formatCount(c.approved)}</td>
                        <td className="mono">{formatCount(c.rejected)}</td>
                        <td className="mono">{formatCount(c.expired)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="table-wrap" tabIndex={0}>
                <table>
                  <caption>By reviewer</caption>
                  <thead>
                    <tr>
                      <th scope="col">Reviewer</th>
                      <th scope="col">Approved</th>
                      <th scope="col">Rejected</th>
                      <th scope="col">Median response</th>
                    </tr>
                  </thead>
                  <tbody>
                    {s.by_approver.map((a) => (
                      <tr key={a.user_id}>
                        <td title={a.user_id}>{a.name}</td>
                        <td className="mono">{formatCount(a.approved)}</td>
                        <td className="mono">{formatCount(a.rejected)}</td>
                        <td>{minutes(a.median_minutes)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </>
        )}
      </QueryView>
    </div>
  );
}

function Policies({ range }: { range: DayRange }) {
  const policies = usePolicyEffectiveness(range);
  return (
    <div className="panel">
      <h2>Policy rules</h2>
      <QueryView query={policies}>
        {(p) => (
          <>
            <p className="muted">{formatCount(p.decisions)} decisions in this range.</p>
            <h3>Most matched</h3>
            {p.rules.length === 0 ? (
              <p className="muted">No policy rule matched in this range.</p>
            ) : (
              <table>
                <thead>
                  <tr>
                    <th scope="col">Rule</th>
                    <th scope="col">Effect</th>
                    <th scope="col">Matches</th>
                    <th scope="col">Last</th>
                  </tr>
                </thead>
                <tbody>
                  {p.rules.slice(0, 15).map((r) => (
                    <tr key={`${r.policy}/${r.rule_id}/${r.effect}/${r.enforcement}`}>
                      <td>
                        {r.policy} / <code>{r.rule_id}</code>
                      </td>
                      <td>
                        {r.effect}
                        {r.enforcement === "audit" && <span className="muted"> (audit only)</span>}
                      </td>
                      <td className="mono">{formatCount(r.matches)}</td>
                      <td>{formatDateTime(r.last_matched_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            <h3>Never matched</h3>
            {p.never_triggered.length === 0 ? (
              <p className="muted">Every rule in force matched at least once.</p>
            ) : (
              <>
                <p className="hint">
                  These rules are in force but matched nothing in this range. They may guard against something rare, or their match may be wrong.
                </p>
                <ul>
                  {p.never_triggered.map((r) => (
                    <li key={`${r.policy}/${r.rule_id}`}>
                      {r.policy} / <code>{r.rule_id}</code> <span className="muted">({r.effect})</span>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </>
        )}
      </QueryView>
    </div>
  );
}

function Tuning({ range }: { range: DayRange }) {
  const tuning = useRiskTuning(range);
  return (
    <div className="panel">
      <h2>Risk weight suggestions</h2>
      <p className="hint">Based on what reviewers decided. Nothing changes until someone edits the risk configuration.</p>
      <QueryView query={tuning} isEmpty={(t) => t.suggestions.length === 0} empty="No suggestions: there isn't a clear pattern in this range.">
        {(t) => (
          <>
            {t.suggestions.map((s, i) => (
              <p key={`${s.kind}-${s.rule_id ?? i}`} className="suggestion">
                {s.message}
              </p>
            ))}
          </>
        )}
      </QueryView>
    </div>
  );
}

function WeeklyReport() {
  const { session } = useSession();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const download = async () => {
    setBusy(true);
    setError(null);
    try {
      const url = new URL("/v1/analytics/reports/weekly?format=markdown", window.location.origin);
      const response = await authorisedFetch(session)(new Request(url));
      if (!response.ok) throw await problemFrom(response);
      const name = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") ?? "")?.[1] ?? "reinly-weekly.md";
      const href = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = href;
      link.download = name;
      link.click();
      URL.revokeObjectURL(href);
    } catch (err) {
      setError(describeError(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div>
      <button type="button" onClick={() => void download()} disabled={busy}>
        {busy ? "Preparing…" : "Download last week's report"}
      </button>
      {error && (
        <span className="err" role="alert">
          {error}
        </span>
      )}
    </div>
  );
}
