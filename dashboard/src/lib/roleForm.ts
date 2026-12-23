/** Form mode for roles (13.6.6): what an agent may do, and where. */
import { stringify } from "yaml";

import { isObj, only, readDocument, strings } from "./policyForm";
import { fromPattern, joinWords, KIND_LIST, KINDS, lowerFirst, NAME, RESOURCE, type Kind, type Verb } from "./resources";

export interface FormPermission {
  kind: Kind;
  verbs: Verb[];
  resources: string[];
}

export interface FormRole {
  name: string;
  description: string;
  permissions: FormPermission[];
}

export function emptyPermission(kind: Kind = "file"): FormPermission {
  const verbs = Object.keys(KINDS[kind].verbs) as Verb[];
  // With one possible verb, choosing the kind already says it.
  return { kind, verbs: verbs.length === 1 ? verbs : [], resources: [KINDS[kind].presets[0]?.pattern ?? ""] };
}

export function emptyRole(): FormRole {
  return { name: "", description: "", permissions: [emptyPermission()] };
}

/** Parse YAML into the form, or say why the form can't show it. Nothing is dropped silently. */
export function roleFromYaml(source: string): { form: FormRole } | { unsupported: string } {
  const read = readDocument(source);
  if ("unsupported" in read) return read;
  const { root } = read;
  if (root.kind !== "Role") return { unsupported: "This isn't a role." };
  const meta = isObj(root.metadata) ? root.metadata : {};
  const spec = isObj(root.spec) ? root.spec : {};
  const extra = only(root, ["apiVersion", "kind", "metadata", "spec"]) ?? only(meta, ["name", "description"]) ?? only(spec, ["permissions"]);
  if (extra) return { unsupported: `The form can't show: ${extra}.` };
  if (!Array.isArray(spec.permissions)) return { unsupported: "spec.permissions must be a list." };
  const permissions: FormPermission[] = [];
  for (const raw of spec.permissions as unknown[]) {
    if (!isObj(raw) || only(raw, ["verbs", "resources"])) return { unsupported: "A permission has fields the form can't show." };
    const verbs = strings(raw.verbs);
    const resources = strings(raw.resources);
    if (!verbs || !resources) return { unsupported: "A permission has a list the form can't read." };
    // One permission may cover several kinds; the form shows one block for each.
    const byKind = new Map<Kind, string[]>();
    for (const r of resources) {
      const kind = KIND_LIST.find((k) => r.startsWith(`${k}:`));
      if (!kind) return { unsupported: `The form can't show the resource "${r}".` };
      byKind.set(kind, [...(byKind.get(kind) ?? []), r]);
    }
    if (!byKind.size) return { unsupported: "A permission doesn't say where it applies." };
    for (const [kind, places] of byKind) {
      const unused = verbs.filter((v) => !(v in KINDS[kind].verbs));
      if (unused.length) return { unsupported: `"${unused.join(", ")}" has no meaning for ${KINDS[kind].label.toLowerCase()}.` };
      permissions.push({ kind, verbs: verbs as Verb[], resources: places });
    }
  }
  return {
    form: { name: String(meta.name ?? ""), description: typeof meta.description === "string" ? meta.description : "", permissions },
  };
}

export function roleToYaml(form: FormRole): string {
  const metadata: Record<string, unknown> = { name: form.name };
  if (form.description.trim()) metadata.description = form.description;
  // An unfinished "only these" block must stay visible in the form, so keep its kind with an empty place.
  const permissions = form.permissions.map((p) => ({ verbs: p.verbs, resources: p.resources.length ? p.resources : [`${p.kind}:`] }));
  return stringify({ apiVersion: "reinly.dev/v1", kind: "Role", metadata, spec: { permissions } }, { lineWidth: 0 });
}

export function roleProblems(form: FormRole): string[] {
  const problems: string[] = [];
  if (!NAME.test(form.name)) problems.push("Name: lowercase letters, digits and dashes, starting with a letter or digit.");
  if (!form.permissions.length) problems.push("Add at least one thing the agent can do.");
  form.permissions.forEach((p, i) => {
    const label = `${KINDS[p.kind].label} (permission ${i + 1})`;
    if (!p.verbs.length) problems.push(`${label}: tick at least one thing the agent can do.`);
    const places = p.resources.filter((r) => r !== `${p.kind}:`);
    if (!places.length) problems.push(`${label}: say where.`);
    for (const r of places) {
      if (!RESOURCE.test(r) || !r.startsWith(`${p.kind}:`)) problems.push(`${label}: "${fromPattern(r, p.kind)}" isn't a place Reinly understands.`);
    }
  });
  return problems;
}

/** The role in plain English, for the summary shown before saving. */
export function describeRole(form: FormRole): { can: string[]; cannot: string[] } {
  const can: string[] = [];
  const granted = new Set<string>();
  for (const p of form.permissions) {
    const info = KINDS[p.kind];
    const places = p.resources.filter((r) => r !== `${p.kind}:`);
    if (!p.verbs.length || !places.length) continue;
    p.verbs.forEach((v) => granted.add(`${p.kind}:${v}`));
    const preset = places.length === 1 ? info.presets.find((x) => x.pattern === places[0]) : undefined;
    const where = preset ? lowerFirst(preset.label) : `only: ${places.map((r) => fromPattern(r, p.kind)).join(", ")}`;
    can.push(`${joinWords(p.verbs.map((v, i) => (i ? lowerFirst(info.verbs[v] ?? v) : (info.verbs[v] ?? v))), "and")} (${where})`);
  }
  const cannot = KIND_LIST.flatMap((k) =>
    Object.entries(KINDS[k].verbs).filter(([v]) => !granted.has(`${k}:${v}`)).map(([, label]) => lowerFirst(label)),
  );
  return { can, cannot };
}
