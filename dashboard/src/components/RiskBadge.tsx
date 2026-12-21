import type { components } from "../api/schema";

export type Category = components["schemas"]["Category"];

const ICONS: Record<Category, React.ReactNode> = {
  LOW: <path d="M2.5 6.2l2.2 2.2 4.8-4.9" fill="none" stroke="currentColor" strokeWidth="1.8" />,
  MEDIUM: (
    <>
      <circle cx="6" cy="6" r="4.2" fill="none" stroke="currentColor" strokeWidth="1.6" />
      <path d="M6 3.6V6l1.6 1" fill="none" stroke="currentColor" strokeWidth="1.4" />
    </>
  ),
  HIGH: (
    <>
      <path d="M6 1.5l4.8 8.6H1.2z" fill="none" stroke="currentColor" strokeWidth="1.5" />
      <path d="M6 5v2.3M6 8.4v.2" stroke="currentColor" strokeWidth="1.5" />
    </>
  ),
  PROHIBITED: (
    <>
      <circle cx="6" cy="6" r="4.4" fill="none" stroke="currentColor" strokeWidth="1.6" />
      <path d="M3 9l6-6" stroke="currentColor" strokeWidth="1.6" />
    </>
  ),
};

export const MEANING: Record<Category, string> = {
  LOW: "Ran automatically",
  MEDIUM: "Asked a human",
  HIGH: "Flagged for a human",
  PROHIBITED: "Blocked by policy",
};

/** Icon + label + colour, never colour alone (design system §2). */
export function RiskBadge({ category, score }: { category: Category | null | undefined; score?: number | null }) {
  if (!category) return <span className="muted">—</span>;
  return (
    <>
      <span className={`risk ${category}`} title={MEANING[category]}>
        <svg viewBox="0 0 12 12" aria-hidden="true">
          {ICONS[category]}
        </svg>
        {category}
      </span>
      {score !== null && score !== undefined && (
        <span className="score" aria-label={`risk score ${score}`}>
          {score}
        </span>
      )}
    </>
  );
}
