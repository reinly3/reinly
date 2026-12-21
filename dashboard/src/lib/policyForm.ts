/**
 * Form mode for policies (13.6.2, 13.6.3): restricted resources and approval requirements.
 *
 * The form covers the common shape: rules that deny or require approval for some action
 * types on some resources, optionally scoped to roles. Anything the form can't represent
 * (other match keys, scoping by agent or team, Role documents) stays in YAML mode, so the
 * form never silently drops part of a policy.
 */
import { parseAllDocuments, stringify } from "yaml";

export type Effect = "deny" | "require_approval" | "allow";

export interface FormRule {
  id: string;
  description: string;
  effect: Effect;
  actions: string[];
  resources: string[];
  exclude: string[];
  message: string;
  flagged: boolean;
  minApprovers: number;
  ttlMinutes: number;
  forbidOwner: boolean;
}

export interface FormPolicy {
  name: string;
  description: string;
  enforcement: "enforce" | "dry_run";
  priority: number;
  roles: string[];
  rules: FormRule[];
}

export const ACTION_TYPES = [
  "file_read",
  "file_write",
  "file_modify",
  "file_delete",
  "terminal_exec",
  "db_query",
  "db_write",
  "api_call",
  "git_commit",
  "git_push",
  "other",
] as const;

export function emptyRule(n = 1): FormRule {
  return {
    id: `rule-${n}`,
    description: "",
    effect: "require_approval",
    actions: [],
    resources: [],
    exclude: [],
    message: "",
    flagged: false,
    minApprovers: 1,
    ttlMinutes: 30,
    forbidOwner: false,
  };
}

export function emptyPolicy(): FormPolicy {
  return { name: "", description: "", enforcement: "enforce", priority: 100, roles: [], rules: [emptyRule()] };
}

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const strings = (v: unknown): string[] | null =>
  v === undefined ? [] : Array.isArray(v) && v.every((x) => typeof x === "string") ? (v as string[]) : null;

function only(obj: Obj, allowed: string[]): string | null {
  const extra = Object.keys(obj).filter((k) => !allowed.includes(k));
  return extra.length ? extra.join(", ") : null;
}

/** Parse YAML into the form, or say why the form can't show it. */
export function fromYaml(source: string): { form: FormPolicy } | { unsupported: string } {
  let docs;
  try {
    docs = parseAllDocuments(source);
  } catch (e) {
    return { unsupported: `The YAML doesn't parse: ${(e as Error).message}` };
  }
  if (!Array.isArray(docs) || docs.length !== 1) return { unsupported: "The form edits one document at a time." };
  const doc = docs[0];
  if (!doc || doc.errors.length) return { unsupported: `The YAML doesn't parse: ${doc?.errors[0]?.message ?? "empty"}` };
  const root: unknown = doc.toJS();
  if (!isObj(root) || root.kind !== "Policy") return { unsupported: "The form edits Policy documents; Roles stay in YAML." };
  const meta = isObj(root.metadata) ? root.metadata : {};
  const spec = isObj(root.spec) ? root.spec : {};
  if (only(meta, ["name", "description"])) return { unsupported: `The form can't show metadata: ${only(meta, ["name", "description"])}.` };
  if (only(spec, ["priority", "enforcement", "scope", "rules"])) return { unsupported: `The form can't show spec: ${only(spec, ["priority", "enforcement", "scope", "rules"])}.` };
  let roles: string[] = [];
  if (spec.scope !== undefined) {
    if (!isObj(spec.scope) || only(spec.scope, ["roles"])) return { unsupported: "The form can only scope a policy by role." };
    const r = strings(spec.scope.roles);
    if (!r) return { unsupported: "scope.roles must be a list of names." };
    roles = r;
  }
  if (!Array.isArray(spec.rules)) return { unsupported: "spec.rules must be a list." };
  const rules: FormRule[] = [];
  for (const raw of spec.rules as unknown[]) {
    if (!isObj(raw)) return { unsupported: "Each rule must be an object." };
    const extraRule = only(raw, ["id", "description", "effect", "actions", "match", "approval", "message"]);
    if (extraRule) return { unsupported: `The form can't show rule fields: ${extraRule}.` };
    const match = raw.match === undefined ? {} : raw.match;
    if (!isObj(match)) return { unsupported: "match must be an object." };
    const extraMatch = only(match, ["resources", "exclude_resources"]);
    if (extraMatch) return { unsupported: `Rule ${String(raw.id)} matches on ${extraMatch}; edit it as YAML.` };
    const approval = raw.approval === undefined ? {} : raw.approval;
    if (!isObj(approval)) return { unsupported: "approval must be an object." };
    const actions = strings(raw.actions);
    const resources = strings(match.resources);
    const exclude = strings(match.exclude_resources);
    if (!actions || !resources || !exclude) return { unsupported: `Rule ${String(raw.id)} has a list the form can't read.` };
    rules.push({
      id: String(raw.id ?? ""),
      description: typeof raw.description === "string" ? raw.description : "",
      effect: (raw.effect as Effect) ?? "require_approval",
      actions,
      resources,
      exclude,
      message: typeof raw.message === "string" ? raw.message : "",
      flagged: approval.flagged === true,
      minApprovers: typeof approval.min_approvers === "number" ? approval.min_approvers : 1,
      ttlMinutes: typeof approval.ttl_minutes === "number" ? approval.ttl_minutes : 30,
      forbidOwner: approval.forbid_owner_approval === true,
    });
  }
  return {
    form: {
      name: String(meta.name ?? ""),
      description: typeof meta.description === "string" ? meta.description : "",
      enforcement: spec.enforcement === "dry_run" ? "dry_run" : "enforce",
      priority: typeof spec.priority === "number" ? spec.priority : 100,
      roles,
      rules,
    },
  };
}

/** Build the YAML document the API stores. Defaults are left out to keep it short. */
export function toYaml(form: FormPolicy): string {
  const rules = form.rules.map((r) => {
    const rule: Obj = { id: r.id.trim() };
    if (r.description.trim()) rule.description = r.description.trim();
    rule.effect = r.effect;
    rule.actions = r.actions.length ? r.actions : ["*"];
    const resources = r.resources.map((x) => x.trim()).filter(Boolean);
    const exclude = r.exclude.map((x) => x.trim()).filter(Boolean);
    if (resources.length || exclude.length) {
      const match: Obj = {};
      if (resources.length) match.resources = resources;
      if (exclude.length) match.exclude_resources = exclude;
      rule.match = match;
    }
    if (r.effect === "require_approval") {
      const approval: Obj = {};
      if (r.flagged) approval.flagged = true;
      if (r.minApprovers !== 1) approval.min_approvers = r.minApprovers;
      if (r.ttlMinutes !== 30) approval.ttl_minutes = r.ttlMinutes;
      if (r.forbidOwner) approval.forbid_owner_approval = true;
      if (Object.keys(approval).length) rule.approval = approval;
    }
    if (r.message.trim()) rule.message = r.message.trim();
    return rule;
  });
  const spec: Obj = { priority: form.priority };
  if (form.enforcement === "dry_run") spec.enforcement = "dry_run";
  if (form.roles.length) spec.scope = { roles: form.roles };
  spec.rules = rules;
  const metadata: Obj = { name: form.name.trim() };
  if (form.description.trim()) metadata.description = form.description.trim();
  return stringify({ apiVersion: "reinly.dev/v1", kind: "Policy", metadata, spec }, { lineWidth: 0 });
}

/** Checks the server would also make, so the form can point at the field (the server decides). */
export function formProblems(form: FormPolicy): string[] {
  const name = /^[a-z0-9][a-z0-9-]{0,62}$/;
  const problems: string[] = [];
  if (!name.test(form.name)) problems.push("Name: lowercase letters, digits and dashes, starting with a letter or digit.");
  if (!form.rules.length) problems.push("Add at least one rule.");
  const ids = new Set<string>();
  form.rules.forEach((r, i) => {
    const label = `Rule ${i + 1}`;
    if (!name.test(r.id)) problems.push(`${label}: the ID must be lowercase letters, digits and dashes.`);
    if (ids.has(r.id)) problems.push(`${label}: the ID ${r.id} is used twice.`);
    ids.add(r.id);
    if (!r.actions.length) problems.push(`${label}: pick at least one action type.`);
    for (const res of [...r.resources, ...r.exclude].map((x) => x.trim()).filter(Boolean)) {
      if (!/^(file:[^:]+:.+|terminal:.+|database:.+|http:https?:\/\/.+|http:\*\*|git:[^:]+(:.+)?|other:.+|\*\*)$/.test(res)) {
        problems.push(`${label}: "${res}" isn't a resource pattern (e.g. file:workspace:secrets/**).`);
      }
    }
  });
  return problems;
}
