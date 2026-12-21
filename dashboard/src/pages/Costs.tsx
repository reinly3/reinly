/** Cost monitoring placeholder (13.2.3); wired to the cost tracker in Phase 15. */
export function CostsPage() {
  return (
    <>
      <h1>Costs</h1>
      <div className="panel" style={{ marginTop: "var(--space-4)" }}>
        <p>Cost tracking isn't switched on yet.</p>
        <p className="muted">
          Once it is, this page shows token use and API spend per agent and in total, from the usage the SDK reports. Agents
          already send usage records; nothing is lost while this page is empty.
        </p>
      </div>
    </>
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
