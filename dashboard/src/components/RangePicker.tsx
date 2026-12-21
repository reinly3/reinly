import { useState } from "react";

import type { DayRange } from "../api/queries";

/** Analytics days are UTC days (the API's day boundaries). */
export function utcDay(date: Date): string {
  return date.toISOString().slice(0, 10);
}

export function lastUtcDays(n: number, now: Date = new Date()): DayRange {
  const from = new Date(now);
  from.setUTCDate(from.getUTCDate() - (n - 1));
  return { from: utcDay(from), to: utcDay(now) };
}

const PRESETS: [string, number][] = [
  ["Last 7 days", 7],
  ["Last 30 days", 30],
  ["Last 90 days", 90],
];

export function useDayRange(days = 30) {
  return useState<DayRange>(() => lastUtcDays(days));
}

/** One row of range controls above the charts (presets plus explicit dates). */
export function RangePicker({ range, onChange, idPrefix }: { range: DayRange; onChange: (r: DayRange) => void; idPrefix: string }) {
  return (
    <div className="filters" role="group" aria-label="Date range (UTC)">
      {PRESETS.map(([label, n]) => {
        const preset = lastUtcDays(n);
        const on = preset.from === range.from && preset.to === range.to;
        return (
          <button key={n} type="button" aria-pressed={on} className={on ? "btn-primary" : undefined} onClick={() => onChange(preset)}>
            {label}
          </button>
        );
      })}
      <label htmlFor={`${idPrefix}-from`} style={{ alignSelf: "center", margin: 0 }}>
        From
      </label>
      <input id={`${idPrefix}-from`} type="date" value={range.from} max={range.to} onChange={(e) => e.target.value && onChange({ ...range, from: e.target.value })} />
      <label htmlFor={`${idPrefix}-to`} style={{ alignSelf: "center", margin: 0 }}>
        to
      </label>
      <input id={`${idPrefix}-to`} type="date" value={range.to} min={range.from} onChange={(e) => e.target.value && onChange({ ...range, to: e.target.value })} />
      <span className="muted" style={{ alignSelf: "center" }}>
        Days are UTC.
      </span>
    </div>
  );
}
