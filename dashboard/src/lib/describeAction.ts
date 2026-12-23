/**
 * An action in plain words, for the person who approves it (13.5.5, ADR-0009).
 *
 * Everything here is worked out from the stored canonical payload, the same object the hash
 * covers. Nothing comes from the agent's explanation. Two rules keep it honest:
 *
 * - Nothing is left out: a field without wording of its own is listed under "other settings".
 * - When the payload can't be fully explained, `complete` is false and the page opens the
 *   exact payload with a warning, instead of guessing.
 */
import { ACTION_LABELS, lowerFirst } from "./resources";

export interface Fact {
  label: string;
  value: string;
  /** Code, SQL, file content: shown as a block. */
  block?: boolean;
}

export interface Description {
  /** Follows the agent's name: "<agent> wants to …". */
  sentence: string;
  facts: Fact[];
  /** Fields whose names the agent chose, kept apart so they can't pose as Reinly's facts. */
  data: Fact[];
  dataTitle: string;
  undo: string;
  warnings: string[];
  complete: boolean;
}

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);

const MAX_BLOCK = 4000;
const NO_UNDO = "Reinly can't undo it.";
const READS = "This only asks to read, so there should be nothing to undo.";
// Control, zero-width and direction-changing characters can make text look like something else.
// eslint-disable-next-line no-control-regex
const HIDDEN = /[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u00ad\u061c\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]/g;

/** Make characters that hide or reorder text visible, e.g. as [U+202E]. */
export function reveal(text: string): string {
  return text.replace(HIDDEN, (c) => `[U+${c.charCodeAt(0).toString(16).toUpperCase().padStart(4, "0")}]`);
}

function show(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

/** Quote an argument list the way a shell would need it, so word boundaries stay visible. */
export function commandLine(argv: unknown[]): string {
  return argv.map((a) => (/^[\w@%+=:,./-]+$/.test(String(a)) ? String(a) : `'${String(a).replace(/'/g, "'\\''")}'`)).join(" ");
}

/** Reads fields and remembers which ones were explained, so the rest can be listed. */
class Fields {
  private readonly left: Map<string, unknown>;
  constructor(source: unknown) {
    this.left = new Map(isObj(source) ? Object.entries(source) : []);
  }
  take(name: string): unknown {
    const value = this.left.get(name);
    this.left.delete(name);
    return value;
  }
  /** A field that must be text; anything else means we don't understand the payload. */
  text(name: string): string {
    const value = this.take(name);
    if (typeof value !== "string" || !value) throw new Error(`no ${name}`);
    return value;
  }
  /** Drop a field only when it holds its harmless default. */
  ignore(name: string, value: unknown): void {
    if (this.left.get(name) === value) this.left.delete(name);
  }
  rest(): Fact[] {
    return [...this.left].map(([k, v]) => ({ label: `Other setting: ${k}`, value: show(v) }));
  }
}

interface Draft {
  sentence: string;
  facts: Fact[];
  data?: Fact[];
  dataTitle?: string;
  undo: string;
  warnings?: string[];
}

/** Names the agent chose go in quotes, so they can't read as part of Reinly's sentence. */
const quoted = (name: string) => `“${name.replace(/[“”]/g, '"')}”`;

/** Which file, and in which registered storage area ("root"). */
function filePlace(t: Fields): { path: string; facts: Fact[] } {
  const root = t.text("root");
  const path = t.text("path");
  return { path, facts: [{ label: "File or folder", value: path }, { label: "In the storage area", value: root }] };
}

function entries(value: Obj): Fact[] {
  return Object.entries(value).map(([label, v]) => ({ label, value: show(v), block: isObj(v) || Array.isArray(v) }));
}

function encoded(p: Fields, name: string, label: string, warnings: string[]): Fact {
  const encoding = p.take("encoding") ?? "utf-8";
  const value = p.take(name);
  if (typeof value !== "string") throw new Error(`no ${name}`);
  if (encoding !== "utf-8") warnings.push(`The content is encoded (${show(encoding)}), so it can't be read here.`);
  return { label, value: value === "" ? "(empty)" : value, block: value !== "" };
}

const DESCRIBE: Record<string, (t: Fields, p: Fields) => Draft> = {
  file_read: (t, p) => {
    const { path, facts } = filePlace(t);
    p.ignore("encoding", "utf-8");
    p.ignore("max_bytes", 1_048_576);
    return { sentence: `read the file ${quoted(path)}`, facts, undo: READS };
  },
  file_write: (t, p) => {
    const { path, facts } = filePlace(t);
    const warnings: string[] = [];
    const content = encoded(p, "content", "New content", warnings);
    const replace = p.take("overwrite") === true;
    p.ignore("create_dirs", false);
    return {
      sentence: replace ? `create or replace the file ${quoted(path)}` : `create the file ${quoted(path)}`,
      facts: [...facts, { label: "If the file exists", value: replace ? "Its content is replaced" : "Nothing is written" }, content],
      undo: replace ? "If the file already exists, its old content is lost." : "Yes, by deleting the new file.",
      warnings,
    };
  },
  file_modify: (t, p) => {
    const { path, facts } = filePlace(t);
    return {
      sentence: `change the file ${quoted(path)}`,
      facts: [...facts, { label: "Changes (- removed, + added)", value: p.text("patch"), block: true }],
      undo: "Only by changing it back by hand.",
    };
  },
  file_delete: (t, p) => {
    const { path, facts } = filePlace(t);
    const all = p.take("recursive") === true;
    return {
      sentence: all ? `delete ${quoted(path)} and everything inside it` : `delete ${quoted(path)}`,
      facts,
      undo: "Reinly can't bring it back.",
    };
  },
  terminal_exec: (t, p) => {
    const sandbox = t.text("sandbox");
    const argv = p.take("argv");
    const shell = p.take("shell");
    const command = typeof shell === "string" && shell ? shell : Array.isArray(argv) && argv.length ? commandLine(argv) : null;
    if (!command) throw new Error("no command");
    p.ignore("timeout_seconds", 60);
    const facts: Fact[] = [{ label: "Command", value: command, block: true }, { label: "Where", value: `The “${sandbox}” sandbox` }];
    const cwd = p.take("cwd");
    if (cwd !== undefined) facts.push({ label: "In the folder", value: show(cwd) });
    const stdin = p.take("stdin");
    if (stdin !== undefined) facts.push({ label: "Text typed into it", value: show(stdin), block: true });
    const env = p.take("env");
    return {
      sentence: "run a command",
      facts,
      data: isObj(env) ? entries(env) : env === undefined ? [] : [{ label: "env", value: show(env) }],
      dataTitle: "Settings it passes to the command",
      undo: `Depends on the command. ${NO_UNDO}`,
    };
  },
  db_query: (t, p) => sql(t, p, "look up data in", "A look-up shouldn't change anything. Check that the SQL only reads."),
  db_write: (t, p) => sql(t, p, "add, change or delete data in", NO_UNDO),
  api_call: (t, p) => {
    const raw = t.text("url");
    const url = new URL(raw);
    const method = p.text("method");
    const reads = ["GET", "HEAD", "OPTIONS"].includes(method);
    const warnings: string[] = [];
    if (url.protocol !== "https:") warnings.push("The connection isn't encrypted (http), so others could read it.");
    if (url.username || url.password) warnings.push("The address contains a user name or password.");
    if (/(^|\.)xn--/.test(url.hostname)) warnings.push("The site's name uses special letters that can imitate another site's name.");
    const facts: Fact[] = [
      { label: "Site", value: url.host },
      { label: "Full address", value: raw },
      { label: "Kind of request", value: `${method} (${reads ? "asks for information" : method === "DELETE" ? "deletes" : "sends or changes information"})` },
    ];
    const credential = p.take("credential_ref");
    if (credential !== undefined) facts.push({ label: "Signs in with", value: `The stored credential “${show(credential)}”` });
    p.ignore("timeout_seconds", 30);
    const encoding = p.take("body_encoding") ?? "json";
    const body = p.take("body");
    if (encoding === "base64" && body !== undefined) warnings.push("The information is encoded (base64), so it can't be read here.");
    const headers = p.take("headers");
    const data = [
      ...(body === undefined || body === null ? [] : isObj(body) ? entries(body) : [{ label: "body", value: show(body), block: true }]),
      ...(isObj(headers) ? entries(headers).map((h) => ({ ...h, label: `header ${h.label}` })) : headers === undefined ? [] : [{ label: "headers", value: show(headers) }]),
    ];
    const verb = reads ? "get information from" : method === "DELETE" ? "delete something on" : "send information to";
    return { sentence: `${verb} ${url.host}`, facts, data, dataTitle: "Information it sends", undo: reads ? READS : NO_UNDO, warnings };
  },
  git_commit: (t, p) => {
    const repo = t.text("repo");
    const branch = p.text("branch");
    const paths = p.take("paths");
    return {
      sentence: `save changes to the branch ${quoted(branch)} of ${repo}`,
      facts: [
        { label: "Repository", value: repo },
        { label: "Branch", value: branch },
        { label: "Files", value: Array.isArray(paths) ? paths.map(show).join("\n") : "Every changed file", block: Array.isArray(paths) },
        { label: "Commit message", value: p.text("message") },
      ],
      undo: "Yes, with another commit.",
    };
  },
  git_push: (t, p) => {
    const repo = t.text("repo");
    const branch = p.text("branch");
    const force = p.take("force") === true;
    return {
      sentence: force ? `overwrite the branch ${quoted(branch)} of ${repo}` : `publish the branch ${quoted(branch)} of ${repo}`,
      facts: [
        { label: "Repository", value: repo },
        { label: "Branch", value: branch },
        { label: "Sent to", value: show(p.take("remote") ?? "origin") },
        ...(force ? [{ label: "Force push", value: "Yes: it can erase other people's work" }] : []),
      ],
      undo: force ? "Work that is overwritten can be lost." : "Once published, others may already have it.",
    };
  },
  other: (t, p) => {
    const tool = t.text("resource");
    const args = p.take("arguments");
    return {
      sentence: `use the tool ${quoted(tool)}`,
      facts: [{ label: "Tool", value: tool }, { label: "What it asks the tool to do", value: p.text("operation") }],
      data: isObj(args) ? entries(args) : args === undefined ? [] : [{ label: "arguments", value: show(args) }],
      dataTitle: "Information it gives the tool",
      undo: NO_UNDO,
      warnings: ["Reinly doesn't know what this tool does."],
    };
  },
};

function sql(t: Fields, p: Fields, verb: string, undo: string): Draft {
  const database = t.text("connection");
  const facts: Fact[] = [{ label: "Database", value: database }, { label: "SQL", value: p.text("sql"), block: true }];
  const values = p.take("params");
  if (values !== undefined) facts.push({ label: "Values used in it", value: show(values), block: true });
  p.ignore("max_rows", 1000);
  p.ignore("timeout_seconds", 30);
  return { sentence: `${verb} the database ${database}`, facts, undo };
}

/** Longer than fits: say so, rather than showing a harmless-looking beginning. */
function tidy(facts: Fact[], problems: { cut: boolean; hidden: boolean }): Fact[] {
  return facts.map((f) => {
    const label = reveal(f.label);
    let value = reveal(f.value);
    if (label !== f.label || value !== f.value) problems.hidden = true;
    if (value.length > MAX_BLOCK) {
      problems.cut = true;
      value = `${value.slice(0, MAX_BLOCK)}\n… ${value.length - MAX_BLOCK} more characters: see the exact payload.`;
    }
    return { ...f, label, value };
  });
}

export function describeAction(payload: unknown): Description {
  const type = isObj(payload) ? String(payload.type) : "";
  const describe = Object.hasOwn(DESCRIBE, type) ? DESCRIBE[type] : undefined;
  let draft: Draft | null = null;
  if (isObj(payload) && describe) {
    try {
      const target = new Fields(payload.target);
      const params = new Fields(payload.parameters);
      target.take("kind"); // repeats the type
      draft = describe(target, params);
      const known = new Fields(payload);
      for (const name of ["schema_version", "tenant_id", "agent_id", "type", "target", "parameters"]) known.take(name);
      draft.facts = [...draft.facts, ...target.rest(), ...params.rest(), ...known.rest()];
    } catch {
      draft = null; // not the shape we know: show the payload instead of guessing
    }
  }
  if (!draft) {
    const label = Object.hasOwn(ACTION_LABELS, type) ? ACTION_LABELS[type] : undefined;
    return {
      sentence: label ? lowerFirst(label) : "do something Reinly can't put into plain words",
      facts: [],
      data: [],
      dataTitle: "",
      undo: "Unknown.",
      warnings: ["Reinly can't explain this request in plain words. Read the exact payload before you decide."],
      complete: false,
    };
  }
  const problems = { cut: false, hidden: false };
  const facts = tidy(draft.facts, problems);
  const data = tidy(draft.data ?? [], problems);
  const sentence = reveal(draft.sentence);
  const warnings = [...(draft.warnings ?? [])];
  if (problems.hidden || sentence !== draft.sentence) warnings.push("It contains hidden characters, shown here as [U+…]. They can disguise what a text says.");
  if (problems.cut) warnings.push("Some of it is too long to show here. Read the rest in the exact payload.");
  return { sentence, facts, data, dataTitle: draft.dataTitle ?? "", undo: draft.undo, warnings, complete: warnings.length === 0 };
}

/** Risk rules (default-weights.yaml) as reasons a person understands. */
export const RISK_REASONS: Record<string, string> = {
  "target.sensitivity_internal": "It touches something internal to your organisation.",
  "target.sensitivity_confidential": "It touches something marked confidential.",
  "target.sensitivity_restricted": "It touches something marked restricted.",
  "target.system_path": "It touches the computer's system files.",
  "target.secrets_file": "The file may hold passwords or keys.",
  "target.config_file": "It touches a configuration file.",
  "target.ci_or_infra_file": "It touches files that control builds or servers.",
  "cmd.shell_string": "It is a free-form command, which is harder to check.",
  "cmd.sudo": "The command asks for administrator rights.",
  "cmd.recursive_delete": "The command deletes a folder and everything in it.",
  "cmd.force_flag": "The command skips safety questions.",
  "cmd.pipe_to_shell": "The command runs code it receives from somewhere else.",
  "cmd.obfuscation": "The command is written in a way that hides what it does.",
  "cmd.network_fetch": "The command downloads or sends something over the network.",
  "cmd.package_install": "The command installs software.",
  "cmd.redirect_overwrite": "The command writes over a file.",
  "cmd.process_or_system": "The command controls programs or the system.",
  "sql.ddl": "It changes how the database is built.",
  "sql.drop_or_truncate": "It deletes a whole table or everything in it.",
  "sql.update_without_where": "It changes every row, not just some.",
  "sql.delete_without_where": "It deletes every row, not just some.",
  "sql.write_in_query_type": "It says it only reads, but the SQL changes data.",
  "sql.permission_change": "It changes who can use the database.",
  "sql.multiple_statements": "It runs several database commands at once.",
  "http.mutating_method": "It sends or changes information on another site.",
  "http.delete_method": "It deletes something on another site.",
  "http.unregistered_host": "Nobody has registered this site with Reinly.",
  "http.internal_address": "It reaches into a private network.",
  "http.sensitive_endpoint": "The address looks like it handles something sensitive, such as money or accounts.",
  "git.force_push": "It can erase work that others have published.",
  "git.protected_branch": "It touches a protected branch.",
  "scope.recursive": "It affects a folder and everything in it.",
  "scope.many_files": "It affects many files.",
  "scope.many_rows": "It affects many rows.",
  "scope.overwrite": "It may replace something that already exists.",
  "scope.irreversible": "It can't be undone.",
  "env.production": "It touches a live (production) system.",
  "env.staging": "It touches a staging system.",
  "agent.high_denial_rate": "Many of this agent's recent requests were refused.",
  "agent.rate_spike": "This agent is much busier than usual.",
  "agent.new_agent": "This agent is less than a day old.",
  "agent.advisory_mode": "The agent would run this itself, not through Reinly's gateway.",
};

interface Matched {
  policy: string;
  rule_id: string;
  effect: string;
  enforcement?: string;
}

/** Why a person is asked: policies first, then the risk reasons, strongest first. */
export function whyAsked(matched: Matched[] | undefined, explanation: unknown, outsideRoles: boolean): string[] {
  const reasons = (matched ?? [])
    .filter((m) => m.effect === "require_approval" && m.enforcement !== "dry_run")
    .map((m) => `Your policy “${m.policy}” says a person must approve this (rule ${m.rule_id}).`);
  if (outsideRoles) reasons.push("The agent's roles don't allow this, so it needs an exception.");
  const groups = isObj(explanation) && Array.isArray(explanation.groups) ? (explanation.groups as { rules?: { id: string; points: number }[] }[]) : [];
  const rules = groups.flatMap((g) => g.rules ?? []).sort((a, b) => b.points - a.points);
  for (const r of rules) reasons.push(Object.hasOwn(RISK_REASONS, r.id) ? (RISK_REASONS[r.id] as string) : `The risk rule “${r.id}” matched.`);
  return reasons.length ? [...new Set(reasons)] : ["Actions of this kind need a person by default."];
}
