import { useNavigate, useParams } from "react-router-dom";

import { usePolicies, type Schemas } from "../api/queries";
import { Drawer } from "../components/Overlay";
import { QueryView } from "../components/States";
import { formatDateTime } from "../lib/format";

type PolicyDoc = Schemas["PolicyDocument"];

function enforcement(doc: PolicyDoc): string {
  const spec = (doc.content as unknown as { spec?: { enforcement?: string } } | undefined)?.spec;
  if (doc.kind === "Role") return "—";
  return spec?.enforcement === "dry_run" ? "Dry run" : "Enforced";
}

/** Policy list and read-only detail (13.6.1). Editing, the simulator and history come next. */
export function PoliciesPage() {
  const navigate = useNavigate();
  const { policyId } = useParams();
  const policies = usePolicies();
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Policies and roles</h1>
          <p className="muted" style={{ margin: 0 }}>
            A policy deny always wins over the risk score. Editing in the dashboard comes in the next release; until then use
            the policy API (<code>PUT /v1/policies/&#123;id&#125;</code> or <code>POST /v1/policies/import</code>).
          </p>
        </div>
      </div>
      <QueryView query={policies} isEmpty={(d) => d.length === 0} empty="No policies yet.">
        {(data) => (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Kind</th>
                  <th>Version</th>
                  <th>Enforcement</th>
                  <th>Updated</th>
                </tr>
              </thead>
              <tbody>
                {data.map((p) => (
                  <tr key={p.policy_id} className="clickable" onClick={() => navigate(`/policies/${p.policy_id}`)}>
                    <td>
                      <strong>{p.name}</strong>
                    </td>
                    <td>{p.kind}</td>
                    <td className="mono">v{p.version}</td>
                    <td>{enforcement(p)}</td>
                    <td className="muted">{formatDateTime(p.updated_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </QueryView>
      {policyId && policies.data && (
        <PolicyDrawer doc={policies.data.find((p) => p.policy_id === policyId)} onClose={() => navigate("/policies")} />
      )}
    </>
  );
}

function PolicyDrawer({ doc, onClose }: { doc: PolicyDoc | undefined; onClose: () => void }) {
  return (
    <Drawer open title={doc?.name ?? "Policy"} onClose={onClose}>
      {!doc ? (
        <p className="muted">This policy no longer exists.</p>
      ) : (
        <>
          <dl className="kv">
            <dt>Kind</dt>
            <dd>{doc.kind}</dd>
            <dt>Version</dt>
            <dd className="mono">v{doc.version}</dd>
            <dt>Enforcement</dt>
            <dd>{enforcement(doc)}</dd>
            <dt>Updated</dt>
            <dd>{formatDateTime(doc.updated_at)}</dd>
          </dl>
          <h3>Source</h3>
          <pre className="payload">{doc.source_yaml ?? JSON.stringify(doc.content, null, 2)}</pre>
        </>
      )}
    </Drawer>
  );
}
