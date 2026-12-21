import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { ApiError, describeError } from "../api/problem";
import {
  useAgents,
  usePolicy,
  usePolicyVersions,
  useRollbackPolicy,
  useSavePolicy,
  useSimulate,
  useValidatePolicy,
  type Schemas,
} from "../api/queries";
import { can } from "../auth/session";
import { useUser } from "../auth/SessionProvider";
import { Modal } from "../components/Overlay";
import { RiskBadge } from "../components/RiskBadge";
import { RiskExplanation } from "../components/RiskExplanation";
import { QueryView } from "../components/States";
import { useToast } from "../components/Toast";
import { template } from "../lib/actionTemplates";
import { formatDateTime } from "../lib/format";
import {
  ACTION_TYPES,
  emptyPolicy,
  emptyRule,
  formProblems,
  fromYaml,
  toYaml,
  type FormPolicy,
  type FormRule,
} from "../lib/policyForm";

type Tab = "edit" | "versions" | "test";

/** /policies/new and /policies/:policyId — editor, version history and simulator (13.6.2–13.6.5). */
export function PolicyEditorPage() {
  const { policyId } = useParams();
  const policy = usePolicy(policyId);
  if (!policyId) return <PolicyWorkspace doc={null} />;
  return <QueryView query={policy}>{(doc) => <PolicyWorkspace key={`${doc.policy_id}-${doc.version}`} doc={doc} />}</QueryView>;
}

function PolicyWorkspace({ doc }: { doc: Schemas["PolicyDocument"] | null }) {
  const user = useUser();
  const editable = can.manageAgents(user.role); // superadmin only (x-roles on PUT/POST)
  const [tab, setTab] = useState<Tab>("edit");
  const initial = doc?.source_yaml ?? toYaml(emptyPolicy());
  const [yaml, setYaml] = useState(initial);
  const dirty = yaml !== initial;

  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  return (
    <>
      <p style={{ margin: 0 }}>
        <Link to="/policies">Policies and roles</Link>
      </p>
      <div className="page-head">
        <h1>
          {doc ? doc.name : "New policy"}{" "}
          {doc && <span className="mono muted" style={{ fontSize: "var(--text-md)" }}>v{doc.version}</span>}
        </h1>
        {dirty && <span className="status pending_approval">Unsaved changes</span>}
      </div>
      <div className="tabs" role="tablist" aria-label="Policy">
        {(
          [
            ["edit", editable ? "Edit" : "Source"],
            ...(doc ? [["versions", "Versions"]] : []),
            ["test", "Test an action"],
          ] as [Tab, string][]
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            role="tab"
            id={`tab-${id}`}
            aria-selected={tab === id}
            aria-controls={`panel-${id}`}
            className={tab === id ? "tab active" : "tab"}
            onClick={() => setTab(id)}
          >
            {label}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {tab === "edit" && <Editor doc={doc} yaml={yaml} setYaml={setYaml} editable={editable} />}
        {tab === "versions" && doc && <Versions doc={doc} editable={editable} dirty={dirty} />}
        {tab === "test" && <Simulator draft={dirty ? yaml : null} />}
      </div>
    </>
  );
}

// ------------------------------------------------------------------ editor (13.6.2, 13.6.3)

function Editor({
  doc,
  yaml,
  setYaml,
  editable,
}: {
  doc: Schemas["PolicyDocument"] | null;
  yaml: string;
  setYaml: (v: string) => void;
  editable: boolean;
}) {
  const user = useUser();
  const navigate = useNavigate();
  const toast = useToast();
  const parsed = fromYaml(yaml);
  const formable = "form" in parsed;
  const [mode, setMode] = useState<"form" | "yaml">(formable && editable ? "form" : "yaml");
  const [note, setNote] = useState("");
  const validate = useValidatePolicy();
  const save = useSavePolicy(doc?.policy_id);
  const problems = mode === "form" && formable ? formProblems(parsed.form) : [];
  const nextVersion = (doc?.version ?? 0) + 1;

  const onSave = (e: React.FormEvent) => {
    e.preventDefault();
    save.mutate(
      { source_yaml: yaml, change_note: note.trim(), version: doc?.version },
      {
        onSuccess: (saved) => {
          toast(doc ? `Saved version ${saved.version}` : "Created");
          setNote("");
          navigate(`/policies/${saved.policy_id}`, { replace: true });
        },
      },
    );
  };

  const saveErrors =
    save.error instanceof ApiError && Array.isArray(save.error.problem.errors) ? save.error.problem.errors : [];
  const conflict = save.error instanceof ApiError && save.error.status === 409;

  return (
    <div className="panel">
      {editable && (
        <div className="segmented" role="group" aria-label="Editor mode">
          <button type="button" aria-pressed={mode === "form"} disabled={!formable} onClick={() => setMode("form")}>
            Form
          </button>
          <button type="button" aria-pressed={mode === "yaml"} onClick={() => setMode("yaml")}>
            YAML
          </button>
        </div>
      )}
      {editable && !formable && <p className="hint">{parsed.unsupported} The form is off for this document.</p>}

      {mode === "form" && formable && editable ? (
        <PolicyForm form={parsed.form} onChange={(f) => setYaml(toYaml(f))} />
      ) : (
        <div className="field">
          <label htmlFor="policy-yaml">{editable ? "Policy YAML" : "Policy source (read-only for your role)"}</label>
          <textarea
            id="policy-yaml"
            rows={24}
            spellCheck={false}
            value={yaml}
            readOnly={!editable}
            onChange={(e) => setYaml(e.target.value)}
          />
        </div>
      )}

      {problems.length > 0 && (
        <ul className="err" aria-live="polite">
          {problems.map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ul>
      )}

      {(can.approve(user.role) || editable) && (
        <div className="actions-row" style={{ justifyContent: "flex-start" }}>
          <button type="button" onClick={() => validate.mutate(yaml)} disabled={validate.isPending}>
            Check this policy
          </button>
        </div>
      )}
      {validate.error && <p className="err" role="alert">{describeError(validate.error)}</p>}
      {validate.data && <ValidationResult result={validate.data} />}

      {editable && (
        <form onSubmit={onSave} style={{ marginTop: "var(--space-4)" }}>
          <div className="field">
            <label htmlFor="change-note">What changed and why (recorded with the version)</label>
            <input id="change-note" value={note} maxLength={1000} onChange={(e) => setNote(e.target.value)} />
          </div>
          {conflict && (
            <p className="err" role="alert">
              Someone saved a newer version while you were editing. Copy your changes, reload the page and apply them again.
            </p>
          )}
          {save.error && !conflict && (
            <div className="err" role="alert">
              {describeError(save.error)}
              {saveErrors.length > 0 && (
                <ul>
                  {saveErrors.map((er, i) => (
                    <li key={i}>{er.msg}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
          <div className="actions-row">
            <button type="submit" className="btn-primary" disabled={note.trim().length < 3 || problems.length > 0 || save.isPending}>
              {doc ? `Save version ${nextVersion}` : "Create policy"}
            </button>
          </div>
        </form>
      )}
    </div>
  );
}

function ValidationResult({ result }: { result: Schemas["PolicyValidationResult"] }) {
  return (
    <div role="status" style={{ marginTop: "var(--space-3)" }}>
      {result.valid ? (
        <div className="ok-banner">The policy is valid.</div>
      ) : (
        <div className="flag-banner">The policy has errors and can't be saved.</div>
      )}
      {result.errors.length > 0 && (
        <ul className="err">
          {result.errors.map((e, i) => (
            <li key={i}>
              {e.pointer && <code>{e.pointer}</code>} {e.message}
            </li>
          ))}
        </ul>
      )}
      {result.warnings.length > 0 && (
        <>
          <h3>Warnings</h3>
          <ul>
            {result.warnings.map((w, i) => (
              <li key={i}>
                {w.rule_id && <code>{w.rule_id}</code>} {w.message} <span className="muted">({w.code})</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function lines(v: string): string[] {
  return v.split("\n").map((x) => x.trim()).filter(Boolean);
}

/** Restricted resources and approval requirements, as a form (13.6.3). */
function PolicyForm({ form, onChange }: { form: FormPolicy; onChange: (f: FormPolicy) => void }) {
  const set = (patch: Partial<FormPolicy>) => onChange({ ...form, ...patch });
  const setRule = (i: number, patch: Partial<FormRule>) =>
    set({ rules: form.rules.map((r, j) => (j === i ? { ...r, ...patch } : r)) });
  return (
    <div>
      <div className="grid-2">
        <div className="field">
          <label htmlFor="pf-name">Name</label>
          <input id="pf-name" value={form.name} onChange={(e) => set({ name: e.target.value })} />
        </div>
        <div className="field">
          <label htmlFor="pf-roles">Applies to roles</label>
          <input
            id="pf-roles"
            value={form.roles.join(", ")}
            placeholder="Everyone"
            onChange={(e) => set({ roles: e.target.value.split(",").map((x) => x.trim()).filter(Boolean) })}
          />
          <div className="hint">Comma-separated. Leave empty for every agent.</div>
        </div>
      </div>
      <div className="field">
        <label htmlFor="pf-desc">Description</label>
        <input id="pf-desc" value={form.description} onChange={(e) => set({ description: e.target.value })} />
      </div>
      <div className="grid-2">
        <div className="field">
          <label htmlFor="pf-enf">Enforcement</label>
          <select id="pf-enf" value={form.enforcement} onChange={(e) => set({ enforcement: e.target.value as FormPolicy["enforcement"] })}>
            <option value="enforce">Enforced</option>
            <option value="dry_run">Dry run: record matches, don't block</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor="pf-prio">Priority</label>
          <input
            id="pf-prio"
            type="number"
            min={0}
            max={10000}
            value={form.priority}
            onChange={(e) => set({ priority: Number(e.target.value) })}
          />
          <div className="hint">Higher runs first. A deny always wins over an allow.</div>
        </div>
      </div>

      {form.rules.map((rule, i) => (
        <fieldset key={i} className="rule">
          <legend>Rule {i + 1}</legend>
          <div className="grid-2">
            <div className="field">
              <label htmlFor={`r${i}-id`}>Rule ID</label>
              <input id={`r${i}-id`} value={rule.id} onChange={(e) => setRule(i, { id: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor={`r${i}-effect`}>What happens</label>
              <select id={`r${i}-effect`} value={rule.effect} onChange={(e) => setRule(i, { effect: e.target.value as FormRule["effect"] })}>
                <option value="require_approval">Needs approval</option>
                <option value="deny">Blocked (restricted)</option>
                <option value="allow">Allowed</option>
              </select>
            </div>
          </div>
          <fieldset className="checks">
            <legend>Action types</legend>
            {ACTION_TYPES.map((t) => (
              <label key={t}>
                <input
                  type="checkbox"
                  checked={rule.actions.includes(t)}
                  onChange={(e) =>
                    setRule(i, { actions: e.target.checked ? [...rule.actions, t] : rule.actions.filter((a) => a !== t) })
                  }
                />{" "}
                <code>{t}</code>
              </label>
            ))}
          </fieldset>
          <div className="grid-2">
            <div className="field">
              <label htmlFor={`r${i}-res`}>Resources (one pattern per line)</label>
              <textarea
                id={`r${i}-res`}
                rows={3}
                value={rule.resources.join("\n")}
                placeholder="file:workspace:billing/**"
                onChange={(e) => setRule(i, { resources: lines(e.target.value) })}
              />
              <div className="hint">Empty matches every resource of these types.</div>
            </div>
            <div className="field">
              <label htmlFor={`r${i}-exc`}>Except (one pattern per line)</label>
              <textarea
                id={`r${i}-exc`}
                rows={3}
                value={rule.exclude.join("\n")}
                onChange={(e) => setRule(i, { exclude: lines(e.target.value) })}
              />
            </div>
          </div>
          {rule.effect === "require_approval" && (
            <div className="grid-4">
              <label className="inline">
                <input type="checkbox" checked={rule.flagged} onChange={(e) => setRule(i, { flagged: e.target.checked })} /> Flagged (typed hash)
              </label>
              <label className="inline">
                <input type="checkbox" checked={rule.forbidOwner} onChange={(e) => setRule(i, { forbidOwner: e.target.checked })} /> Owner can't approve
              </label>
              <div className="field">
                <label htmlFor={`r${i}-min`}>Approvers needed</label>
                <select id={`r${i}-min`} value={rule.minApprovers} onChange={(e) => setRule(i, { minApprovers: Number(e.target.value) })}>
                  <option value={1}>1</option>
                  <option value={2}>2</option>
                  <option value={3}>3</option>
                </select>
              </div>
              <div className="field">
                <label htmlFor={`r${i}-ttl`}>Expires after (minutes)</label>
                <input
                  id={`r${i}-ttl`}
                  type="number"
                  min={1}
                  max={1440}
                  value={rule.ttlMinutes}
                  onChange={(e) => setRule(i, { ttlMinutes: Number(e.target.value) })}
                />
              </div>
            </div>
          )}
          <div className="field">
            <label htmlFor={`r${i}-msg`}>Message to the agent</label>
            <input id={`r${i}-msg`} value={rule.message} onChange={(e) => setRule(i, { message: e.target.value })} />
          </div>
          {form.rules.length > 1 && (
            <button type="button" className="btn-danger-quiet" onClick={() => set({ rules: form.rules.filter((_, j) => j !== i) })}>
              Remove rule {i + 1}
            </button>
          )}
        </fieldset>
      ))}
      <button type="button" onClick={() => set({ rules: [...form.rules, emptyRule(form.rules.length + 1)] })}>
        Add a rule
      </button>
    </div>
  );
}

// ------------------------------------------------------------------ versions (13.6.5)

function Versions({ doc, editable, dirty }: { doc: Schemas["PolicyDocument"]; editable: boolean; dirty: boolean }) {
  const versions = usePolicyVersions(doc.policy_id);
  const [shown, setShown] = useState<number | null>(null);
  const [target, setTarget] = useState<number | null>(null);
  return (
    <div className="panel">
      <QueryView query={versions} isEmpty={(v) => v.length === 0} empty="No versions.">
        {(list) => (
          <div className="table-wrap" tabIndex={0}>
            <table>
              <thead>
                <tr>
                  <th>Version</th>
                  <th>Saved</th>
                  <th>By</th>
                  <th>Change note</th>
                  <th>
                    <span className="visually-hidden">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {[...list]
                  .sort((a, b) => b.version - a.version)
                  .map((v) => (
                    <tr key={v.version}>
                      <td className="mono">
                        v{v.version}
                        {v.version === doc.version && <span className="muted"> (current)</span>}
                      </td>
                      <td>{formatDateTime(v.created_at)}</td>
                      <td className="mono">{v.created_by}</td>
                      <td style={{ whiteSpace: "normal" }}>{v.change_note ?? "—"}</td>
                      <td>
                        <button type="button" onClick={() => setShown(shown === v.version ? null : v.version)} aria-expanded={shown === v.version}>
                          {shown === v.version ? "Hide" : "Show"}
                        </button>{" "}
                        {editable && v.version !== doc.version && (
                          <button type="button" onClick={() => setTarget(v.version)}>
                            Roll back to v{v.version}
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        )}
      </QueryView>
      {shown !== null && (
        <>
          <h3>Version {shown}</h3>
          <pre className="payload">{versions.data?.find((v) => v.version === shown)?.source_yaml ?? "(no source stored)"}</pre>
        </>
      )}
      {target !== null && <RollbackModal doc={doc} to={target} dirty={dirty} onClose={() => setTarget(null)} />}
    </div>
  );
}

function RollbackModal({ doc, to, dirty, onClose }: { doc: Schemas["PolicyDocument"]; to: number; dirty: boolean; onClose: () => void }) {
  const rollback = useRollbackPolicy(doc.policy_id);
  const toast = useToast();
  const [note, setNote] = useState("");
  return (
    <Modal open title={`Roll back ${doc.name} to v${to}`} onClose={onClose}>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          rollback.mutate(
            { to_version: to, change_note: note.trim() },
            {
              onSuccess: (saved) => {
                toast(`Rolled back: v${saved.version} has the content of v${to}`);
                onClose();
              },
            },
          );
        }}
      >
        <p>
          This saves a new version (v{doc.version + 1}) with the content of v{to}. Nothing is deleted. Agents are evaluated
          against it from the next action.
        </p>
        {dirty && <p className="flag-banner">Your unsaved edits will be discarded.</p>}
        <div className="field">
          <label htmlFor="rb-note">Why (recorded with the version)</label>
          <input id="rb-note" value={note} maxLength={1000} onChange={(e) => setNote(e.target.value)} />
        </div>
        {rollback.error && <p className="err" role="alert">{describeError(rollback.error)}</p>}
        <div className="actions-row">
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn-primary" disabled={note.trim().length < 3 || rollback.isPending}>
            Roll back to v{to}
          </button>
        </div>
      </form>
    </Modal>
  );
}

// ------------------------------------------------------------------ simulator (13.6.4)

function Simulator({ draft }: { draft: string | null }) {
  const user = useUser();
  const agents = useAgents();
  const simulate = useSimulate();
  const [agentId, setAgentId] = useState("");
  const [type, setType] = useState("file_read");
  const [actionJson, setActionJson] = useState(template("file_read"));
  const [useDraft, setUseDraft] = useState(true);
  const [jsonError, setJsonError] = useState<string | null>(null);

  if (!can.approve(user.role)) {
    return <p className="muted panel">Testing actions needs the super admin or approver role.</p>;
  }
  const agentList = agents.data?.items ?? [];
  const chosen = agentId || agentList[0]?.agent_id || "";

  const run = (e: React.FormEvent) => {
    e.preventDefault();
    let action: unknown;
    try {
      action = JSON.parse(actionJson);
      setJsonError(null);
    } catch (err) {
      setJsonError(`The action isn't valid JSON: ${(err as Error).message}`);
      return;
    }
    simulate.mutate({
      agent_id: chosen,
      action: action as Schemas["SimulateRequest"]["action"],
      ...(draft && useDraft ? { draft_source_yaml: draft } : {}),
    });
  };

  const r = simulate.data;
  return (
    <div className="panel">
      <p className="muted">
        Runs an action through the policies and the risk engine without proposing or running it. Nothing is logged as an
        agent action.
      </p>
      <form onSubmit={run}>
        <div className="grid-2">
          <div className="field">
            <label htmlFor="sim-agent">As agent</label>
            <select id="sim-agent" value={chosen} onChange={(e) => setAgentId(e.target.value)}>
              {agentList.length === 0 && <option value="">No agents registered</option>}
              {agentList.map((g) => (
                <option key={g.agent_id} value={g.agent_id}>
                  {g.name} ({g.roles.join(", ") || "no roles"})
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="sim-type">Start from an example</label>
            <select
              id="sim-type"
              value={type}
              onChange={(e) => {
                setType(e.target.value);
                setActionJson(template(e.target.value));
              }}
            >
              {ACTION_TYPES.map((t) => (
                <option key={t} value={t}>
                  {t}
                </option>
              ))}
            </select>
          </div>
        </div>
        <div className="field">
          <label htmlFor="sim-action">Action (JSON)</label>
          <textarea id="sim-action" rows={10} spellCheck={false} value={actionJson} onChange={(e) => setActionJson(e.target.value)} />
        </div>
        {draft && (
          <label className="inline">
            <input type="checkbox" checked={useDraft} onChange={(e) => setUseDraft(e.target.checked)} /> Use my unsaved changes
          </label>
        )}
        {jsonError && <p className="err" role="alert">{jsonError}</p>}
        {simulate.error && <p className="err" role="alert">{describeError(simulate.error)}</p>}
        <div className="actions-row" style={{ justifyContent: "flex-start" }}>
          <button type="submit" className="btn-primary" disabled={!chosen || simulate.isPending}>
            Test this action
          </button>
        </div>
      </form>
      {r && (
        <div aria-live="polite">
          <h3>Result</h3>
          <dl className="kv">
            <dt>Outcome</dt>
            <dd>
              <strong>
                {{ allow: "Allowed", require_approval: "Needs approval", require_flagged_approval: "Needs flagged approval", deny: "Blocked" }[
                  r.decision.outcome
                ]}
              </strong>
              {r.decision.message && <div className="muted">{r.decision.message}</div>}
            </dd>
            <dt>Risk</dt>
            <dd>
              <RiskBadge category={r.decision.category} score={r.decision.risk_score} />
            </dd>
            <dt>Resource</dt>
            <dd className="mono">{r.resource}</dd>
            <dt>Action hash</dt>
            <dd className="mono" style={{ wordBreak: "break-all" }}>{r.action_hash}</dd>
          </dl>
          <RiskExplanation explanation={r.risk_explanation} matched={r.decision.matched_rules} />
          {r.dry_run_matches && r.dry_run_matches.length > 0 && (
            <>
              <h3>Dry-run rules that would have matched</h3>
              <ul>
                {r.dry_run_matches.map((m) => (
                  <li key={`${m.policy}-${m.rule_id}`}>
                    <code>{m.policy}</code>: <code>{m.rule_id}</code> ({m.effect})
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}
    </div>
  );
}
