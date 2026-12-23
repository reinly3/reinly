import { useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { ApiError, describeError } from "../api/problem";
import {
  useAgents,
  usePolicies,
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
import { PolicyForm } from "../components/PolicyForm";
import { RiskBadge } from "../components/RiskBadge";
import { RiskExplanation } from "../components/RiskExplanation";
import { RoleForm } from "../components/RoleForm";
import { QueryView } from "../components/States";
import { useToast } from "../components/Toast";
import { template } from "../lib/actionTemplates";
import { formatDateTime } from "../lib/format";
import { ACTION_TYPES, formProblems, fromYaml, toYaml } from "../lib/policyForm";
import { BLANK, TEMPLATES, type Template } from "../lib/policyTemplates";
import { roleFromYaml, roleProblems, roleToYaml } from "../lib/roleForm";

type Tab = "edit" | "versions" | "test";
type DocKind = "Role" | "Policy";

/** The kind the YAML says it is, so pasting a role into a new policy just works. */
function kindIn(yaml: string, fallback: DocKind): DocKind {
  const found = /^kind:\s*["']?(Role|Policy)\b/m.exec(yaml)?.[1];
  return found === "Role" || found === "Policy" ? found : fallback;
}

/** /policies/new and /policies/:policyId — editor, version history and simulator (13.6.2–13.6.5). */
export function PolicyEditorPage() {
  const { policyId } = useParams();
  const policy = usePolicy(policyId);
  const [params] = useSearchParams();
  const start: DocKind = params.get("kind") === "role" ? "Role" : "Policy";
  if (!policyId) return <PolicyWorkspace key={start} doc={null} start={start} />;
  return <QueryView query={policy}>{(doc) => <PolicyWorkspace key={`${doc.policy_id}-${doc.version}`} doc={doc} />}</QueryView>;
}

function PolicyWorkspace({ doc, start = "Policy" }: { doc: Schemas["PolicyDocument"] | null; start?: DocKind }) {
  const user = useUser();
  const editable = can.manageAgents(user.role); // superadmin only (x-roles on PUT/POST)
  const [tab, setTab] = useState<Tab>("edit");
  const initial = doc?.source_yaml ?? BLANK[start];
  const [yaml, setYaml] = useState(initial);
  const dirty = yaml !== initial;
  const kind = doc ? (doc.kind as DocKind) : kindIn(yaml, start);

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
          {doc ? doc.name : `New ${kind.toLowerCase()}`}{" "}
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
        {tab === "edit" && <Editor doc={doc} kind={kind} yaml={yaml} setYaml={setYaml} editable={editable} />}
        {tab === "versions" && doc && <Versions doc={doc} editable={editable} dirty={dirty} />}
        {tab === "test" && <Simulator draft={dirty ? yaml : null} />}
      </div>
    </>
  );
}

// ------------------------------------------------------------------ editor (13.6.2, 13.6.3)

function Editor({
  doc,
  kind,
  yaml,
  setYaml,
  editable,
}: {
  doc: Schemas["PolicyDocument"] | null;
  kind: DocKind;
  yaml: string;
  setYaml: (v: string) => void;
  editable: boolean;
}) {
  const user = useUser();
  const navigate = useNavigate();
  const toast = useToast();
  const all = usePolicies();
  const [picks, setPicks] = useState(0); // a template starts the form afresh
  const word = kind.toLowerCase();
  const role = kind === "Role" ? roleFromYaml(yaml) : null;
  const policy = kind === "Policy" ? fromYaml(yaml) : null;
  const parsed = role ?? policy ?? { unsupported: "" };
  const formable = "form" in parsed;
  const [mode, setMode] = useState<"form" | "yaml">(formable && editable ? "form" : "yaml");
  const [note, setNote] = useState("");
  const validate = useValidatePolicy();
  const save = useSavePolicy(doc?.policy_id);
  const showForm = mode === "form" && formable && editable;
  const problems: string[] = [];
  if (showForm && role && "form" in role) problems.push(...roleProblems(role.form));
  if (showForm && policy && "form" in policy) problems.push(...formProblems(policy.form));
  if (!doc && formable && (all.data ?? []).some((p) => p.kind === kind && p.name === parsed.form.name)) {
    problems.push(`A ${word} called ${parsed.form.name} already exists. Choose another name.`);
  }
  const nextVersion = (doc?.version ?? 0) + 1;

  const onSave = (e: React.FormEvent) => {
    e.preventDefault();
    save.mutate(
      { source_yaml: yaml, change_note: note.trim(), version: doc?.version },
      {
        onSuccess: (saved) => {
          toast(doc ? `Saved version ${saved.version}` : kind === "Role" ? "Role created. Give it to an agent on the agent's page." : "Policy created");
          setNote("");
          navigate(`/policies/${saved.policy_id}`, { replace: true });
        },
      },
    );
  };

  const saveErrors =
    save.error instanceof ApiError && Array.isArray(save.error.problem.errors) ? save.error.problem.errors : [];
  const conflict = doc !== null && save.error instanceof ApiError && save.error.status === 409;

  return (
    <div className="panel">
      {editable && (
        <p className="muted">
          {kind === "Role"
            ? "A role says what an agent is allowed to do. Create it here, then give it to an agent."
            : "A policy adds limits on top of roles: block something, or ask a person first."}
        </p>
      )}
      {editable && !doc && (
        <TemplatePicker
          kind={kind}
          yaml={yaml}
          onPick={(next) => {
            setYaml(next);
            setPicks(picks + 1);
          }}
        />
      )}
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

      {editable && mode === "yaml" && <p className="hint">For people who know the policy language. The form and the YAML are the same document.</p>}

      {showForm && role && "form" in role ? (
        <RoleForm key={picks} form={role.form} onChange={(f) => setYaml(roleToYaml(f))} />
      ) : showForm && policy && "form" in policy ? (
        <PolicyForm key={picks} form={policy.form} onChange={(f) => setYaml(toYaml(f))} />
      ) : (
        <div className="field">
          <label htmlFor="policy-yaml">{editable ? `${kind} YAML` : `${kind} source (read-only for your role)`}</label>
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
            Check this {word}
          </button>
        </div>
      )}
      {validate.error && <p className="err" role="alert">{describeError(validate.error)}</p>}
      {validate.data && <ValidationResult result={validate.data} word={word} />}

      {editable && (
        <form onSubmit={onSave} style={{ marginTop: "var(--space-4)" }}>
          <div className="field">
            <label htmlFor="change-note">What changed and why (recorded with the version)</label>
            <input id="change-note" value={note} maxLength={1000} aria-describedby="change-note-hint" onChange={(e) => setNote(e.target.value)} />
            <div className="hint" id="change-note-hint">
              A few words are enough. You need this before you can save.
            </div>
          </div>
          {conflict && (
            <p className="err" role="alert">
              Someone saved a newer version while you were editing. Copy your changes, reload the page and apply them again.
            </p>
          )}
          {save.error && !conflict && (
            <div className="err" role="alert">
              {saveErrors.length > 0 ? (
                <>
                  Reinly didn't accept this {word}:
                  <ul>
                    {saveErrors.map((er, i) => (
                      <li key={i}>{er.message}</li>
                    ))}
                  </ul>
                </>
              ) : (
                describeError(save.error)
              )}
            </div>
          )}
          <div className="actions-row">
            <button type="submit" className="btn-primary" disabled={note.trim().length < 3 || problems.length > 0 || save.isPending}>
              {doc ? `Save version ${nextVersion}` : `Create ${word}`}
            </button>
          </div>
        </form>
      )}
    </div>
  );
}

/** Ready-made starting points. Asks before replacing something the person has filled in. */
function TemplatePicker({ kind, yaml, onPick }: { kind: DocKind; yaml: string; onPick: (yaml: string) => void }) {
  const [waiting, setWaiting] = useState<Template | null>(null);
  const untouched = yaml === BLANK[kind] || TEMPLATES[kind].some((t) => t.yaml === yaml);
  const pick = (t: Template) => {
    onPick(t.yaml);
    setWaiting(null);
  };
  return (
    <div className="templates" role="group" aria-label="Start from a template">
      <p>Start from a template, or fill in the form yourself.</p>
      <div className="template-list">
        {TEMPLATES[kind].map((t) => (
          <button key={t.title} type="button" aria-pressed={yaml === t.yaml} onClick={() => (untouched ? pick(t) : setWaiting(t))}>
            <strong>{t.title}</strong>
            <span className="muted">{t.blurb}</span>
          </button>
        ))}
      </div>
      {waiting && (
        <div className="flag-banner" role="alert">
          <p>This replaces what you've filled in with “{waiting.title}”.</p>
          <button type="button" onClick={() => pick(waiting)}>
            Replace it
          </button>{" "}
          <button type="button" onClick={() => setWaiting(null)}>
            Keep mine
          </button>
        </div>
      )}
    </div>
  );
}

function ValidationResult({ result, word }: { result: Schemas["PolicyValidationResult"]; word: string }) {
  return (
    <div role="status" style={{ marginTop: "var(--space-3)" }}>
      {result.valid ? (
        <div className="ok-banner">The {word} is valid.</div>
      ) : (
        <div className="flag-banner">The {word} has errors and can't be saved.</div>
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
