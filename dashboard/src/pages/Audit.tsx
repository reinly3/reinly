import { useState } from "react";

import { authorisedFetch } from "../api/client";
import { describeError, problemFrom } from "../api/problem";
import { useAudit } from "../api/queries";
import { QueryView } from "../components/States";
import { can } from "../auth/session";
import { useSession, useUser } from "../auth/SessionProvider";
import { formatDateTime } from "../lib/format";

function isoDaysAgo(days: number): string {
  return new Date(Date.now() - days * 86_400_000).toISOString().slice(0, 10);
}

/** Audit log viewer with export (13.7.4). Only super admins and auditors can read it. */
export function AuditPage() {
  const user = useUser();
  const allowed = can.readAudit(user.role);
  const [eventType, setEventType] = useState("");
  const [subject, setSubject] = useState("");
  const [applied, setApplied] = useState({ event_type: "", subject_id: "" });
  const audit = useAudit(applied, allowed);

  if (!allowed) {
    return (
      <>
        <h1>Audit log</h1>
        <p className="muted">Only super admins and auditors can read the audit log.</p>
      </>
    );
  }
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Audit log</h1>
          <p className="muted" style={{ margin: 0 }}>
            Append-only and hash-chained. Entries without a chain index are waiting to be sealed.
          </p>
        </div>
      </div>
      <form
        className="filters"
        onSubmit={(e) => {
          e.preventDefault();
          setApplied({ event_type: eventType.trim(), subject_id: subject.trim() });
        }}
      >
        <label className="visually-hidden" htmlFor="a-type">Event type</label>
        <input id="a-type" placeholder="Event type, e.g. action.decided" value={eventType} onChange={(e) => setEventType(e.target.value)} />
        <label className="visually-hidden" htmlFor="a-subject">Subject ID</label>
        <input id="a-subject" placeholder="Subject ID" value={subject} onChange={(e) => setSubject(e.target.value)} />
        <button type="submit">Filter</button>
      </form>
      <ExportForm />
      <QueryView query={audit} isEmpty={(d) => d.items.length === 0} empty="No audit entries match.">
        {(data) => (
          <div className="table-wrap" tabIndex={0}>
            <table>
              <thead>
                <tr>
                  <th>#</th>
                  <th>When</th>
                  <th>Event</th>
                  <th>Actor</th>
                  <th>Subject</th>
                  <th>Hash</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((e, i) => (
                  <tr key={`${e.chain_index ?? "unsealed"}-${e.occurred_at}-${i}`}>
                    <td className="mono">{e.chain_index ?? "—"}</td>
                    <td className="mono">{formatDateTime(e.occurred_at)}</td>
                    <td>
                      <code>{e.event_type}</code>
                    </td>
                    <td className="mono">{e.actor_id}</td>
                    <td className="mono">{e.subject_id}</td>
                    <td className={`mono${e.sealed ? "" : " muted"}`} title={e.hash ?? undefined}>
                      {e.hash ? `${e.hash.slice(0, 4)}…${e.hash.slice(-4)}` : "sealing…"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </QueryView>
    </>
  );
}

function ExportForm() {
  const { session } = useSession();
  const [from, setFrom] = useState(isoDaysAgo(7));
  const [to, setTo] = useState(isoDaysAgo(0));
  const [format, setFormat] = useState<"csv" | "jsonl">("csv");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const download = async () => {
    setBusy(true);
    setError(null);
    try {
      const start = new Date(`${from}T00:00:00`).toISOString();
      const end = new Date(new Date(`${to}T00:00:00`).getTime() + 86_400_000).toISOString();
      const query = new URLSearchParams({ format, from: start, to: end });
      const response = await authorisedFetch(session)(new Request(new URL(`/v1/audit/export?${query}`, window.location.origin)));
      if (!response.ok) throw await problemFrom(response);
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `reinly-audit-${from}-to-${to}.${format}`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(describeError(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="filters" role="group" aria-label="Export">
      <label htmlFor="x-from" style={{ alignSelf: "center", margin: 0 }}>Export from</label>
      <input id="x-from" type="date" value={from} max={to} onChange={(e) => setFrom(e.target.value)} />
      <label htmlFor="x-to" style={{ alignSelf: "center", margin: 0 }}>to</label>
      <input id="x-to" type="date" value={to} min={from} onChange={(e) => setTo(e.target.value)} />
      <label className="visually-hidden" htmlFor="x-format">Format</label>
      <select id="x-format" value={format} onChange={(e) => setFormat(e.target.value as "csv" | "jsonl")}>
        <option value="csv">CSV</option>
        <option value="jsonl">JSON lines</option>
      </select>
      <button type="button" onClick={() => void download()} disabled={busy || !from || !to}>
        {busy ? "Exporting…" : "Export"}
      </button>
      {error && (
        <span className="err" role="alert">
          {error}
        </span>
      )}
    </div>
  );
}
