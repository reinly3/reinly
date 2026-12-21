import { useId, useState } from "react";

import { formatUsd } from "../lib/format";

export interface DayPoint {
  date: string; // YYYY-MM-DD
  cost: number;
  tokens: number;
}

const HEIGHT = 180;
const PAD = { top: 12, right: 12, bottom: 24, left: 56 };
const MAX_BAR = 24;
const GAP = 2;

/** Clean tick steps for a money axis: 1, 2 or 5 × 10^n. */
export function niceTicks(max: number, count = 4): number[] {
  if (max <= 0) return [0];
  const raw = max / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = ([1, 2, 5, 10].find((m) => m * mag >= raw) ?? 10) * mag;
  const ticks = [];
  for (let v = 0; v <= max + step * 1e-9; v += step) ticks.push(Number(v.toPrecision(12)));
  if ((ticks[ticks.length - 1] ?? 0) < max) ticks.push(Number((ticks.length * step).toPrecision(12)));
  return ticks;
}

/**
 * Cost per day: one series, so no legend; the heading says what is plotted. Bars carry a
 * hover/focus tooltip, and the same numbers are in the table view for screen readers.
 */
export function CostChart({ days }: { days: DayPoint[] }) {
  const [active, setActive] = useState<number | null>(null);
  const [showTable, setShowTable] = useState(false);
  const tableId = useId();
  const width = 720;
  const plotW = width - PAD.left - PAD.right;
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  const ticks = niceTicks(Math.max(...days.map((d) => d.cost), 0));
  const top = ticks[ticks.length - 1] || 1;
  const band = days.length ? plotW / days.length : plotW;
  const barW = Math.max(2, Math.min(MAX_BAR, band - GAP));
  const y = (v: number) => PAD.top + plotH - (v / top) * plotH;
  const labelEvery = Math.max(1, Math.ceil(days.length / 8));
  const hovered = active === null ? null : days[active];

  return (
    <div className="chart">
      <div style={{ position: "relative" }}>
        <svg
          viewBox={`0 0 ${width} ${HEIGHT}`}
          width="100%"
          role="img"
          aria-label={`Cost per day, ${days.length} days. Use the table view for the numbers.`}
          onMouseLeave={() => setActive(null)}
        >
          {ticks.map((t) => (
            <g key={t}>
              <line x1={PAD.left} x2={width - PAD.right} y1={y(t)} y2={y(t)} className="grid" />
              <text x={PAD.left - 8} y={y(t)} className="tick" textAnchor="end" dominantBaseline="middle">
                {formatUsd(t)}
              </text>
            </g>
          ))}
          {days.map((d, i) => {
            const x = PAD.left + i * band + (band - barW) / 2;
            const h = Math.max(0, y(0) - y(d.cost));
            const r = Math.min(4, barW / 2, h);
            // Rounded data end, square at the baseline.
            const path =
              h <= 0
                ? ""
                : `M${x},${y(0)} V${y(0) - h + r} Q${x},${y(0) - h} ${x + r},${y(0) - h} H${x + barW - r} Q${x + barW},${y(0) - h} ${x + barW},${y(0) - h + r} V${y(0)} Z`;
            return (
              <g key={d.date}>
                {/* Hit target: the whole band, taller than the bar. */}
                <rect
                  x={PAD.left + i * band}
                  y={PAD.top}
                  width={band}
                  height={plotH}
                  className="hit"
                  role="img"
                  tabIndex={0}
                  aria-label={`${d.date}: ${formatUsd(d.cost)}`}
                  onMouseEnter={() => setActive(i)}
                  onFocus={() => setActive(i)}
                  onBlur={() => setActive(null)}
                />
                {path && <path d={path} className={active === i ? "bar active" : "bar"} pointerEvents="none" />}
                {i % labelEvery === 0 && (
                  <text x={PAD.left + i * band + band / 2} y={HEIGHT - 6} className="tick" textAnchor="middle">
                    {d.date.slice(5)}
                  </text>
                )}
              </g>
            );
          })}
          <line x1={PAD.left} x2={width - PAD.right} y1={y(0)} y2={y(0)} className="axis" />
        </svg>
        {hovered && active !== null && (
          <div
            className="chart-tip"
            role="status"
            style={{ left: `${((PAD.left + active * band + band / 2) / width) * 100}%` }}
          >
            <strong>{hovered.date}</strong>
            <span>{formatUsd(hovered.cost)}</span>
            <span className="muted">{new Intl.NumberFormat("en-US").format(hovered.tokens)} tokens</span>
          </div>
        )}
      </div>
      <button type="button" className="linkish" aria-expanded={showTable} aria-controls={tableId} onClick={() => setShowTable(!showTable)}>
        {showTable ? "Hide the table" : "Show as a table"}
      </button>
      <table id={tableId} className={showTable ? "explain" : "visually-hidden"}>
        <caption className="visually-hidden">Cost per day</caption>
        <thead>
          <tr>
            <th scope="col">Day</th>
            <th scope="col">Cost</th>
            <th scope="col">Tokens</th>
          </tr>
        </thead>
        <tbody>
          {days.map((d) => (
            <tr key={d.date}>
              <td className="mono">{d.date}</td>
              <td className="mono">{formatUsd(d.cost)}</td>
              <td className="mono">{new Intl.NumberFormat("en-US").format(d.tokens)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Every day in the range, so days without usage show as gaps, not missing bars. */
export function fillDays(from: string, to: string, points: { date: string; cost_usd: string; input_tokens: number; output_tokens: number }[]): DayPoint[] {
  const byDate = new Map(points.map((p) => [p.date, p]));
  const out: DayPoint[] = [];
  const day = new Date(`${from}T00:00:00Z`);
  const end = new Date(`${to}T00:00:00Z`);
  while (day <= end && out.length < 400) {
    const key = day.toISOString().slice(0, 10);
    const p = byDate.get(key);
    out.push({ date: key, cost: p ? Number(p.cost_usd) : 0, tokens: p ? p.input_tokens + p.output_tokens : 0 });
    day.setUTCDate(day.getUTCDate() + 1);
  }
  return out;
}
