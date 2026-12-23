import { useState } from "react";

import { describeRole, emptyPermission, type FormPermission, type FormRole } from "../lib/roleForm";
import { fromPattern, KIND_LIST, KINDS, toPattern, type Kind, type Verb } from "../lib/resources";
import { DescriptionField, LinesField, NameField } from "./FormFields";

/** What an agent may do, as questions anyone can answer (13.6.6). */
export function RoleForm({ form, onChange }: { form: FormRole; onChange: (f: FormRole) => void }) {
  const set = (patch: Partial<FormRole>) => onChange({ ...form, ...patch });
  const setPermission = (i: number, p: FormPermission) => set({ permissions: form.permissions.map((x, j) => (j === i ? p : x)) });
  return (
    <div>
      <div className="grid-2">
        <NameField value={form.name} onChange={(name) => set({ name })} />
        <DescriptionField value={form.description} onChange={(description) => set({ description })} />
      </div>
      {form.permissions.map((p, i) => (
        <PermissionFields
          key={i}
          index={i}
          value={p}
          onChange={(next) => setPermission(i, next)}
          onRemove={form.permissions.length > 1 ? () => set({ permissions: form.permissions.filter((_, j) => j !== i) }) : undefined}
        />
      ))}
      <button
        type="button"
        onClick={() => {
          const unused = KIND_LIST.find((k) => !form.permissions.some((p) => p.kind === k)) ?? "file";
          set({ permissions: [...form.permissions, emptyPermission(unused)] });
        }}
      >
        Add something else it can do
      </button>
      <RoleSummary form={form} />
    </div>
  );
}

function PermissionFields({ index, value, onChange, onRemove }: { index: number; value: FormPermission; onChange: (p: FormPermission) => void; onRemove?: () => void }) {
  const info = KINDS[value.kind];
  const places = value.resources.filter((r) => r !== `${value.kind}:`);
  const preset = places.length === 1 ? info.presets.find((x) => x.pattern === places[0]) : undefined;
  // Stays on "only these" while typing, even when the text happens to equal a ready-made answer.
  const [custom, setCustom] = useState(!preset);
  const id = `perm-${index}`;
  return (
    <fieldset className="rule">
      <legend>Permission {index + 1}</legend>
      <div className="grid-2">
        <div className="field">
          <label htmlFor={`${id}-kind`}>The agent can work with</label>
          <select
            id={`${id}-kind`}
            value={value.kind}
            onChange={(e) => {
              setCustom(false);
              onChange(emptyPermission(e.target.value as Kind));
            }}
          >
            {KIND_LIST.map((k) => (
              <option key={k} value={k}>
                {KINDS[k].label}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor={`${id}-where`}>Where?</label>
          <select
            id={`${id}-where`}
            value={custom ? "" : (preset?.pattern ?? "")}
            onChange={(e) => {
              setCustom(!e.target.value);
              onChange({ ...value, resources: e.target.value ? [e.target.value] : [] });
            }}
          >
            {info.presets.map((x) => (
              <option key={x.pattern} value={x.pattern}>
                {x.label}
              </option>
            ))}
            <option value="">{info.someLabel}</option>
          </select>
        </div>
      </div>
      <fieldset className="checks two">
        <legend>What can it do?</legend>
        {(Object.entries(info.verbs) as [Verb, string][]).map(([verb, label]) => (
          <label key={verb}>
            <input
              type="checkbox"
              checked={value.verbs.includes(verb)}
              onChange={(e) => onChange({ ...value, verbs: e.target.checked ? [...value.verbs, verb] : value.verbs.filter((v) => v !== verb) })}
            />
            {label}
          </label>
        ))}
      </fieldset>
      {(custom || !preset) && (
        <LinesField
          key={value.kind}
          id={`${id}-places`}
          label={info.someLabel}
          hint={info.someHint}
          placeholder={info.placeholder}
          value={places}
          show={(r) => fromPattern(r, value.kind)}
          read={(t) => toPattern(t, value.kind)}
          onChange={(resources) => onChange({ ...value, resources })}
        />
      )}
      {onRemove && (
        <button type="button" className="btn-danger-quiet" onClick={onRemove}>
          Remove permission {index + 1}
        </button>
      )}
    </fieldset>
  );
}

function RoleSummary({ form }: { form: FormRole }) {
  const { can, cannot } = describeRole(form);
  return (
    <section className="plain-summary" aria-label="In plain words">
      <h2>In plain words</h2>
      {can.length === 0 ? (
        <p>Tick something above to see what this role allows.</p>
      ) : (
        <>
          <p>An agent with this role can:</p>
          <ul>
            {can.map((line, i) => (
              <li key={i}>{line}</li>
            ))}
          </ul>
          {cannot.length > 0 && <p>This role doesn't let it: {cannot.join(", ")}.</p>}
          <p className="muted">Whatever no role allows is blocked, unless a policy allows it or asks a person. Policies can also add limits to what a role allows.</p>
        </>
      )}
    </section>
  );
}
