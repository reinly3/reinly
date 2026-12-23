import { useState } from "react";

import { NAME, suggestName } from "../lib/resources";

/** A name, with a one-click fix when it has spaces or capitals. */
export function NameField({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const fixed = suggestName(value);
  const offer = value !== "" && !NAME.test(value) && NAME.test(fixed);
  return (
    <div className="field">
      <label htmlFor="pf-name">Name</label>
      <input id="pf-name" value={value} autoComplete="off" aria-describedby="pf-name-hint" onChange={(e) => onChange(e.target.value)} />
      <div className="hint" id="pf-name-hint">
        Lowercase letters, digits and dashes.
        {offer && (
          <>
            {" "}
            <button type="button" className="link" onClick={() => onChange(fixed)}>
              Use {fixed}
            </button>
          </>
        )}
      </div>
    </div>
  );
}

export function DescriptionField({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <div className="field">
      <label htmlFor="pf-desc">What is it for? (optional)</label>
      <input id="pf-desc" value={value} onChange={(e) => onChange(e.target.value)} />
    </div>
  );
}

interface LinesFieldProps {
  id: string;
  label: string;
  hint?: string;
  placeholder?: string;
  value: string[];
  show: (stored: string) => string;
  read: (typed: string) => string;
  onChange: (v: string[]) => void;
}

/**
 * A list with one item per line. It keeps the text as typed (blank lines included) and only
 * rewrites it when the list changes from outside, e.g. when a template is chosen.
 */
export function LinesField({ id, label, hint, placeholder, value, show, read, onChange }: LinesFieldProps) {
  const [text, setText] = useState(() => value.map(show).join("\n"));
  const [seen, setSeen] = useState(value.join("\n"));
  if (value.join("\n") !== seen) {
    setSeen(value.join("\n"));
    setText(value.map(show).join("\n"));
  }
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <textarea
        id={id}
        rows={3}
        value={text}
        placeholder={placeholder}
        aria-describedby={hint ? `${id}-hint` : undefined}
        onChange={(e) => {
          const next = e.target.value.split("\n").map((x) => x.trim()).filter(Boolean).map(read);
          setText(e.target.value);
          setSeen(next.join("\n"));
          onChange(next);
        }}
      />
      {hint && (
        <div className="hint" id={`${id}-hint`}>
          {hint}
        </div>
      )}
    </div>
  );
}
