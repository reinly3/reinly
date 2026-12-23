import { Link, useNavigate } from "react-router-dom";

import { usePolicies, type Schemas } from "../api/queries";
import { can } from "../auth/session";
import { useUser } from "../auth/SessionProvider";
import { QueryView } from "../components/States";
import { formatDateTime } from "../lib/format";

type PolicyDoc = Schemas["PolicyDocument"];

export function enforcement(doc: PolicyDoc): string {
  const spec = (doc.content as unknown as { spec?: { enforcement?: string } } | undefined)?.spec;
  if (doc.kind === "Role") return "—";
  return spec?.enforcement === "dry_run" ? "Dry run" : "Enforced";
}

/** Policy list (13.6.1). Each row opens the editor, history and simulator. */
export function PoliciesPage() {
  const navigate = useNavigate();
  const user = useUser();
  const policies = usePolicies();
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Policies and roles</h1>
          <p className="muted" style={{ margin: 0 }}>
            A policy deny always wins over the risk score. Roles say what agents may do; policies add limits and approvals.
          </p>
        </div>
        {can.manageAgents(user.role) && (
          <div className="actions-row" style={{ marginTop: 0 }}>
            <Link className="btn btn-primary" to="/policies/new?kind=role" style={{ textDecoration: "none" }}>
              New role
            </Link>
            <Link className="btn btn-primary" to="/policies/new" style={{ textDecoration: "none" }}>
              New policy
            </Link>
          </div>
        )}
      </div>
      <QueryView query={policies} isEmpty={(d) => d.length === 0} empty="No policies yet.">
        {(data) => (
          <div className="table-wrap" tabIndex={0}>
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
                      <Link to={`/policies/${p.policy_id}`} onClick={(e) => e.stopPropagation()}>
                        <strong>{p.name}</strong>
                      </Link>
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
    </>
  );
}
