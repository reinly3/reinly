import { useId, useState } from "react";

import type { Category } from "./RiskBadge";
import { MEANING } from "./RiskBadge";
import { niceTicks } from "./CostChart";

export interface RiskDayPoint {
  date: string; // YYYY-MM-DD
  LOW: number;
  MEDIUM: number;
  HIGH: number;
  PROHIBITED: number;
}

/** Stacking order, bottom to top. Colours are --chart-risk-* (validated, light and dark). */
export const RISK_SERIES: Category[] = ["LOW", "MEDIUM", "HIGH", "PROHIBITED"];

const HEIGHT = 200;
const PAD = { top: 12, right: 12, bottom: 24, left: 44 };
const MAX_BAR = 24;
const GAP = 2; // surface gap between bars and between stacked segments
const count = new Intl.NumberFormat("en-US");

function segmentPath(x: number, yTop: number, w: number, h: number, roundTop: boolean): string {
  if (h <= 0) return "";
  const r = roundTop ? Math.min(4, w / 2, h) : 0;
  const yb = yTop + h;
  if (r === 0) return `M${x},${yb} V${yTop} H${x + w} V${yb} Z`;
  return `M${x},${yb} V${yTop + r} Q${x},${yTop} ${x + r},${yTop} H${x + w - r} Q${x + w},${yTop} ${x + w},${yTop + r} V${yb} Z`;
}

/**
 * Actions per day, stacked by risk category. Four series, so a legend with the category icon
 * and meaning; segments are separated by a 2px gap (a secondary cue besides colour). Every day
 * has a hover/focus tooltip and the numbers are in the table view.
 */
export function RiskTrendChart({ days }: { days: RiskDayPoint[] }) {
  const [active, setActive] = useState<number | null>(null);
  const [showTable, setShowTable] = useState(false);
  const tableId = useId();
  const width = 720;
  const plotW = width - PAD.left - PAD.right;
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  const totals = days.map((d) => RISK_SERIES.reduce((n, c) => n + d[c], 0));
  const ticks = niceTicks(Math.max(...totals, 0)).filter((t) => Number.isInteger(t));
  const top = ticks[ticks.length - 1] || 1;
  const band = days.length ? plotW / days.length : plotW;
  const barW = Math.max(2, Math.min(MAX_BAR, band - GAP));
  const scale = plotH / top;
  const baseline = PAD.top + plotH;
  const labelEvery = Math.max(1, Math.ceil(days.length / 8));
  const hovered = active === null ? null : days[active];

  return (
    <div className="chart">
      <ul className="legend" aria-label="Risk categories">
        {RISK_SERIES.map((c) => (
          <li key={c}>
            <span className={`swatch s-${c}`} aria-hidden="true" />
            {c.charAt(0) + c.slice(1).toLowerCase()} <span className="muted">({MEANING[c].toLowerCase()})</span>
          </li>
        ))}
      </ul>
      <div style={{ position: "relative" }}>
        <svg
          viewBox={`0 0 ${width} ${HEIGHT}`}
          width="100%"
          role="img"
          aria-label={`Actions per day by risk category, ${days.length} days. Use the table view for the numbers.`}
          onMouseLeave={() => setActive(null)}
        >
          {ticks.map((t) => (
            <g key={t}>
              <line x1={PAD.left} x2={width - PAD.right} y1={baseline - t * scale} y2={baseline - t * scale} className="grid" />
              <text x={PAD.left - 8} y={baseline - t * scale} className="tick" textAnchor="end" dominantBaseline="middle">
                {count.format(t)}
              </text>
            </g>
          ))}
          {days.map((d, i) => {
            const x = PAD.left + i * band + (band - barW) / 2;
            const present = RISK_SERIES.filter((c) => d[c] > 0);
            const last = present[present.length - 1];
            let y = baseline;
            const segments = present.map((c, k) => {
              const full = d[c] * scale;
              // A gap above every segment but the top one; never eat a whole thin segment.
              const gap = k < present.length - 1 ? Math.min(GAP, full / 2) : 0;
              const h = full - gap;
              y -= full;
              const yTop = y + gap;
              return (
                <path
                  key={c}
                  d={segmentPath(x, yTop, barW, h, c === last)}
                  className={`seg s-${c}${active === i ? " active" : ""}`}
                  pointerEvents="none"
                />
              );
            });
            return (
              <g key={d.date}>
                <rect
                  x={PAD.left + i * band}
                  y={PAD.top}
                  width={band}
                  height={plotH}
                  className="hit"
                  role="img"
                  tabIndex={0}
                  aria-label={`${d.date}: ${totals[i]} actions, ${RISK_SERIES.map((c) => `${d[c]} ${c.toLowerCase()}`).join(", ")}`}
                  onMouseEnter={() => setActive(i)}
                  onFocus={() => setActive(i)}
                  onBlur={() => setActive(null)}
                />
                {segments}
                {i % labelEvery === 0 && (
                  <text x={PAD.left + i * band + band / 2} y={HEIGHT - 6} className="tick" textAnchor="middle">
                    {d.date.slice(5)}
                  </text>
                )}
              </g>
            );
          })}
          <line x1={PAD.left} x2={width - PAD.right} y1={baseline} y2={baseline} className="axis" />
        </svg>
        {hovered && active !== null && (
          <div className="chart-tip" role="status" style={{ left: `${((PAD.left + active * band + band / 2) / width) * 100}%` }}>
            <strong>{hovered.date}</strong>
            <span>{count.format(totals[active] ?? 0)} actions</span>
            {[...RISK_SERIES].reverse().map((c) => (
              <span key={c} className="tip-row">
                <span className={`swatch s-${c}`} aria-hidden="true" />
                {c.charAt(0) + c.slice(1).toLowerCase()} <span className="mono">{count.format(hovered[c])}</span>
              </span>
            ))}
          </div>
        )}
      </div>
      <button type="button" className="linkish" aria-expanded={showTable} aria-controls={tableId} onClick={() => setShowTable(!showTable)}>
        {showTable ? "Hide the table" : "Show as a table"}
      </button>
      <table id={tableId} className={showTable ? "explain" : "visually-hidden"}>
        <caption className="visually-hidden">Actions per day by risk category</caption>
        <thead>
          <tr>
            <th scope="col">Day</th>
            {RISK_SERIES.map((c) => (
              <th scope="col" key={c}>
                {c}
              </th>
            ))}
            <th scope="col">Total</th>
          </tr>
        </thead>
        <tbody>
          {days.map((d, i) => (
            <tr key={d.date}>
              <td className="mono">{d.date}</td>
              {RISK_SERIES.map((c) => (
                <td className="mono" key={c}>
                  {count.format(d[c])}
                </td>
              ))}
              <td className="mono">{count.format(totals[i] ?? 0)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
