import { useState } from "react";

/** The exact payload, in mono, with a copy button (13.5.2). Rendered as text, never HTML. */
export function PayloadBlock({ value, label = "Exact payload" }: { value: unknown; label?: string }) {
  const text = JSON.stringify(value, null, 2);
  const [copied, setCopied] = useState(false);
  return (
    <div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h3>{label}</h3>
        <button
          type="button"
          className="copy"
          onClick={() => {
            void navigator.clipboard?.writeText(text).then(() => setCopied(true));
          }}
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="payload">{text}</pre>
    </div>
  );
}

/** Agent-written text is fenced off and labelled as untrusted (T-08, T-10). */
export function UntrustedBox({ context, note }: { context: Record<string, unknown> | null | undefined; note?: string }) {
  const reasoning = context && typeof context.agent_reasoning === "string" ? context.agent_reasoning : null;
  const rest = context ? Object.fromEntries(Object.entries(context).filter(([k]) => k !== "agent_reasoning")) : {};
  if (!reasoning && Object.keys(rest).length === 0) return null;
  return (
    <div className="untrusted">
      <strong>Agent's own explanation (untrusted)</strong>
      {note && <p className="muted" style={{ margin: 0 }}>{note}</p>}
      {reasoning && <p style={{ whiteSpace: "pre-wrap", margin: 0 }}>{reasoning}</p>}
      {Object.keys(rest).length > 0 && <pre className="payload">{JSON.stringify(rest, null, 2)}</pre>}
    </div>
  );
}
