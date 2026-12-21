/** Action builders (the canonical action schema, docs/architecture/schemas/action.schema.json). */

export type ActionType =
  | "file_read" | "file_write" | "file_modify" | "file_delete"
  | "terminal_exec" | "db_query" | "db_write" | "api_call"
  | "git_commit" | "git_push" | "other";

export interface Action {
  readonly schema_version: "1.0";
  readonly type: ActionType;
  readonly target: Readonly<Record<string, unknown>>;
  readonly parameters: Readonly<Record<string, unknown>>;
  readonly context: Readonly<Record<string, unknown>>;
}

function clean(values: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(values).filter(([, v]) => v !== undefined && v !== null));
}

export function action(
  type: ActionType,
  target: Record<string, unknown>,
  parameters: Record<string, unknown> = {},
  context: Record<string, unknown> = {},
): Action {
  return Object.freeze({ schema_version: "1.0" as const, type, target, parameters: clean(parameters), context });
}

/** A copy of the action with extra context (agent reasoning, tool name, session...). */
export function withContext(base: Action, context: Record<string, unknown>): Action {
  return action(base.type, { ...base.target }, { ...base.parameters }, { ...base.context, ...clean(context) });
}

/** Short human description, e.g. `file:workspace:src/app.ts`. */
export function describe(a: Action): string {
  const target = a.target;
  const root = typeof target["root"] === "string" ? `${target["root"]}:` : "";
  for (const key of ["path", "url", "connection", "repo", "sandbox", "resource"]) {
    if (key in target) return `${String(target["kind"])}:${root}${String(target[key])}`;
  }
  return String(target["kind"]);
}

export const fileRead = (root: string, path: string, opts: { encoding?: string; maxBytes?: number } = {}): Action =>
  action("file_read", { kind: "file", root, path }, { encoding: opts.encoding, max_bytes: opts.maxBytes });

export const fileWrite = (
  root: string,
  path: string,
  content: string,
  opts: { encoding?: string; overwrite?: boolean; createDirs?: boolean } = {},
): Action =>
  action("file_write", { kind: "file", root, path }, {
    content, encoding: opts.encoding, overwrite: opts.overwrite, create_dirs: opts.createDirs,
  });

export const fileModify = (root: string, path: string, patch: string): Action =>
  action("file_modify", { kind: "file", root, path }, { patch });

export const fileDelete = (root: string, path: string, opts: { recursive?: boolean } = {}): Action =>
  action("file_delete", { kind: "file", root, path }, { recursive: opts.recursive });

/** Prefer `argv`; a `shell` string scores higher and many sandboxes refuse it. */
export function terminal(
  command: { argv: string[]; shell?: never } | { shell: string; argv?: never },
  opts: { sandbox?: string; cwd?: string; env?: Record<string, string>; stdin?: string; timeoutSeconds?: number } = {},
): Action {
  if (("argv" in command && command.argv) === ("shell" in command && command.shell !== undefined)) {
    throw new TypeError("give exactly one of argv or shell");
  }
  return action("terminal_exec", { kind: "terminal", sandbox: opts.sandbox ?? "default" }, {
    argv: command.argv ? [...command.argv] : undefined,
    shell: command.shell,
    cwd: opts.cwd,
    env: opts.env,
    stdin: opts.stdin,
    timeout_seconds: opts.timeoutSeconds,
  });
}

export const dbQuery = (
  connection: string,
  sql: string,
  opts: { params?: unknown[]; maxRows?: number; timeoutSeconds?: number } = {},
): Action =>
  action("db_query", { kind: "database", connection }, {
    sql, params: opts.params, max_rows: opts.maxRows, timeout_seconds: opts.timeoutSeconds,
  });

export const dbWrite = (
  connection: string,
  sql: string,
  opts: { params?: unknown[]; timeoutSeconds?: number } = {},
): Action =>
  action("db_write", { kind: "database", connection }, {
    sql, params: opts.params, timeout_seconds: opts.timeoutSeconds,
  });

/** `credentialRef` names a credential the gateway holds; never pass secrets here. */
export const apiCall = (
  url: string,
  method = "GET",
  opts: {
    headers?: Record<string, string>;
    body?: unknown;
    bodyEncoding?: string;
    credentialRef?: string;
    timeoutSeconds?: number;
  } = {},
): Action =>
  action("api_call", { kind: "http", url }, {
    method: method.toUpperCase(),
    headers: opts.headers,
    body: opts.body,
    body_encoding: opts.bodyEncoding,
    credential_ref: opts.credentialRef,
    timeout_seconds: opts.timeoutSeconds,
  });

export const gitCommit = (repo: string, branch: string, message: string, opts: { paths?: string[] } = {}): Action =>
  action("git_commit", { kind: "git", repo }, { branch, message, paths: opts.paths });

export const gitPush = (repo: string, branch: string, opts: { remote?: string; force?: boolean } = {}): Action =>
  action("git_push", { kind: "git", repo }, { branch, remote: opts.remote, force: opts.force });

/** Tools with no specific type (an MCP tool, a SaaS call). Always advisory or reviewed. */
export const other = (resource: string, operation: string, args?: Record<string, unknown>): Action =>
  action("other", { kind: "other", resource }, { operation, arguments: args });
