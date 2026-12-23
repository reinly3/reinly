import { usePolicies } from "../api/queries";
import { ACTION_TYPES, describeRule, nextRule, type FormPolicy, type FormRule } from "../lib/policyForm";
import { ACTION_LABELS, fromPattern, toPattern } from "../lib/resources";
import { DescriptionField, LinesField, NameField } from "./FormFields";

/** Limits and approval requirements, as questions anyone can answer (13.6.3, 13.6.6). */
export function PolicyForm({ form, onChange }: { form: FormPolicy; onChange: (f: FormPolicy) => void }) {
  const policies = usePolicies();
  const known = (policies.data ?? []).filter((p) => p.kind === "Role").map((p) => p.name);
  const roles = [...new Set([...known, ...form.roles])].sort();
  const set = (patch: Partial<FormPolicy>) => onChange({ ...form, ...patch });
  const setRule = (i: number, patch: Partial<FormRule>) => set({ rules: form.rules.map((r, j) => (j === i ? { ...r, ...patch } : r)) });
  return (
    <div>
      <div className="grid-2">
        <NameField value={form.name} onChange={(name) => set({ name })} />
        <DescriptionField value={form.description} onChange={(description) => set({ description })} />
      </div>
      <fieldset className="checks">
        <legend>Which agents? Tick roles, or leave all empty for every agent.</legend>
        {roles.map((name) => (
          <label key={name}>
            <input
              type="checkbox"
              checked={form.roles.includes(name)}
              onChange={(e) => set({ roles: e.target.checked ? [...form.roles, name] : form.roles.filter((r) => r !== name) })}
            />
            {name}
            {policies.data && !known.includes(name) && <span className="muted">(this role doesn't exist)</span>}
          </label>
        ))}
      </fieldset>
      {form.rules.map((rule, i) => (
        <RuleFields
          key={i}
          index={i}
          rule={rule}
          onChange={(patch) => setRule(i, patch)}
          onRemove={form.rules.length > 1 ? () => set({ rules: form.rules.filter((_, j) => j !== i) }) : undefined}
        />
      ))}
      <button type="button" onClick={() => set({ rules: [...form.rules, nextRule(form.rules)] })}>
        Add a rule
      </button>
      <div className="grid-2" style={{ marginTop: "var(--space-4)" }}>
        <div className="field">
          <label htmlFor="pf-enf">Is it switched on?</label>
          <select id="pf-enf" value={form.enforcement} onChange={(e) => set({ enforcement: e.target.value as FormPolicy["enforcement"] })}>
            <option value="enforce">Yes, enforce it</option>
            <option value="dry_run">Dry run: only record what it would have done</option>
          </select>
        </div>
      </div>
      <details className="more">
        <summary>More options for this policy</summary>
        <div className="field">
          <label htmlFor="pf-prio">Priority</label>
          <input id="pf-prio" type="number" min={0} max={10000} value={form.priority} onChange={(e) => set({ priority: Number(e.target.value) })} />
          <div className="hint">Only changes the order rules are listed in. Blocking always wins, whatever the priority.</div>
        </div>
      </details>
      <section className="plain-summary" aria-label="In plain words">
        <h2>In plain words</h2>
        {form.enforcement === "dry_run" && <p>Dry run: nothing is stopped yet. Reinly only records what would have happened.</p>}
        <ul>
          {form.rules.map((rule, i) => (
            <li key={i}>{describeRule(rule, form.roles)}</li>
          ))}
        </ul>
      </section>
    </div>
  );
}

function RuleFields({ index: i, rule, onChange, onRemove }: { index: number; rule: FormRule; onChange: (patch: Partial<FormRule>) => void; onRemove?: () => void }) {
  // Wildcards such as "file_*" come from YAML; show them so they can be seen and removed.
  const actions = [...ACTION_TYPES, ...rule.actions.filter((a) => !(ACTION_TYPES as readonly string[]).includes(a))];
  return (
    <fieldset className="rule">
      <legend>Rule {i + 1}</legend>
      <fieldset className="checks two">
        <legend>When an agent tries to</legend>
        {actions.map((t) => (
          <label key={t}>
            <input
              type="checkbox"
              checked={rule.actions.includes(t)}
              onChange={(e) => onChange({ actions: e.target.checked ? [...rule.actions, t] : rule.actions.filter((a) => a !== t) })}
            />
            {ACTION_LABELS[t] ?? t} <code className="muted">{t}</code>
          </label>
        ))}
      </fieldset>
      <div className="grid-2">
        <div className="field">
          <label htmlFor={`r${i}-effect`}>What should happen?</label>
          <select id={`r${i}-effect`} value={rule.effect} onChange={(e) => onChange({ effect: e.target.value as FormRule["effect"] })}>
            <option value="require_approval">Ask a person first</option>
            <option value="deny">Block it</option>
            <option value="allow">Allow it</option>
          </select>
        </div>
        <LinesField
          id={`r${i}-res`}
          label="Only in these places (optional)"
          hint="One per line. End a folder with a slash. Empty means everywhere."
          placeholder={"billing/\nhttps://api.example.com/**"}
          value={rule.resources}
          show={(r) => fromPattern(r)}
          read={(t) => toPattern(t)}
          onChange={(resources) => onChange({ resources })}
        />
      </div>
      {rule.effect === "require_approval" && (
        <>
          <div className="grid-2">
            <div className="field">
              <label htmlFor={`r${i}-min`}>How many people must approve?</label>
              <select id={`r${i}-min`} value={rule.minApprovers} onChange={(e) => onChange({ minApprovers: Number(e.target.value) })}>
                <option value={1}>1</option>
                <option value={2}>2</option>
                <option value={3}>3</option>
              </select>
            </div>
            <div className="field">
              <label htmlFor={`r${i}-ttl`}>Expires after (minutes)</label>
              <input id={`r${i}-ttl`} type="number" min={1} max={1440} value={rule.ttlMinutes} onChange={(e) => onChange({ ttlMinutes: Number(e.target.value) })} />
              <div className="hint">If nobody answers in time, the action doesn't run.</div>
            </div>
          </div>
          <fieldset className="checks">
            <legend>Extra care</legend>
            <label>
              <input type="checkbox" checked={rule.flagged} onChange={(e) => onChange({ flagged: e.target.checked })} />
              Flagged as high risk: the approver must type a code, and the agent's owner can't approve
            </label>
            <label>
              <input type="checkbox" checked={rule.forbidOwner} onChange={(e) => onChange({ forbidOwner: e.target.checked })} />
              The agent's owner can't approve
            </label>
          </fieldset>
        </>
      )}
      <details className="more">
        <summary>More options for rule {i + 1}</summary>
        <div className="grid-2">
          <LinesField
            id={`r${i}-exc`}
            label="Except in these places"
            hint="One per line."
            value={rule.exclude}
            show={(r) => fromPattern(r)}
            read={(t) => toPattern(t)}
            onChange={(exclude) => onChange({ exclude })}
          />
          <div>
            <div className="field">
              <label htmlFor={`r${i}-msg`}>Message to the agent</label>
              <input id={`r${i}-msg`} value={rule.message} onChange={(e) => onChange({ message: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor={`r${i}-id`}>Rule ID (shown in approvals and the audit log)</label>
              <input id={`r${i}-id`} value={rule.id} onChange={(e) => onChange({ id: e.target.value })} />
            </div>
          </div>
        </div>
      </details>
      {onRemove && (
        <button type="button" className="btn-danger-quiet" onClick={onRemove}>
          Remove rule {i + 1}
        </button>
      )}
    </fieldset>
  );
}
