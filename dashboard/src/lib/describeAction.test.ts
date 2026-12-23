import { readFileSync } from "node:fs";

import { parse } from "yaml";
import { describe, expect, it } from "vitest";

import { commandLine, describeAction, reveal, RISK_REASONS, whyAsked, type Description } from "./describeAction";

const act = (type: string, target: object, parameters: object, extra: object = {}) =>
  describeAction({ schema_version: "1.0", tenant_id: "ten_x", agent_id: "agt_x", type, target, parameters, ...extra });
const text = (d: Description) => [d.sentence, ...[...d.facts, ...d.data].flatMap((f) => [f.label, f.value]), ...d.warnings].join("\n");
const FILE = { kind: "file", root: "workspace", path: "reports/june.md" };
const refund = (body: unknown, more: object = {}) =>
  act("api_call", { kind: "http", url: "https://bank.example.com/v1/refunds" }, { method: "POST", body, body_encoding: "json", timeout_seconds: 30, ...more });

describe("sentences", () => {
  it.each([
    ["file_read", FILE, { encoding: "utf-8", max_bytes: 1048576 }, "read the file “reports/june.md”"],
    ["file_write", FILE, { content: "x", overwrite: false }, "create the file “reports/june.md”"],
    ["file_write", FILE, { content: "x", overwrite: true }, "create or replace the file “reports/june.md”"],
    ["file_modify", FILE, { patch: "-a\n+b" }, "change the file “reports/june.md”"],
    ["file_delete", { ...FILE, path: "build" }, { recursive: true }, "delete “build” and everything inside it"],
    ["terminal_exec", { kind: "terminal", sandbox: "default" }, { argv: ["pytest", "-q"], timeout_seconds: 60 }, "run a command"],
    ["db_query", { kind: "database", connection: "app_db" }, { sql: "SELECT 1" }, "look up data in the database app_db"],
    ["db_write", { kind: "database", connection: "app_db" }, { sql: "DELETE FROM a" }, "add, change or delete data in the database app_db"],
    ["api_call", { kind: "http", url: "https://api.example.com/x" }, { method: "GET" }, "get information from api.example.com"],
    ["git_push", { kind: "git", repo: "app" }, { branch: "main", force: true }, "overwrite the branch “main” of app"],
    ["git_push", { kind: "git", repo: "app" }, { branch: "x", remote: "origin", force: false }, "publish the branch “x” of app"],
  ])("%s", (type, target, params, sentence) => {
    const d = act(type, target, params);
    expect(d.sentence).toBe(sentence);
    expect(d.complete).toBe(true);
  });

  it("shows the refund's exact figures", () => {
    const d = refund({ order: 1042, amount: 4900, currency: "USD" });
    expect(d.sentence).toBe("send information to bank.example.com");
    expect(d.data).toEqual([
      { label: "order", value: "1042", block: false },
      { label: "amount", value: "4900", block: false },
      { label: "currency", value: "USD", block: false },
    ]);
    expect(d.undo).toMatch(/can't undo/);
  });
});

describe("nothing is hidden from the approver", () => {
  const examples = JSON.parse(readFileSync("../docs/architecture/schemas/examples/actions.valid.json", "utf-8")) as unknown;
  const list = (Array.isArray(examples) ? examples : Object.values(examples as object).flat()) as Record<string, unknown>[];
  const actions = list.map((e) => (e.action ?? e) as Record<string, unknown>).filter((a) => typeof a.type === "string");
  const schema = JSON.parse(readFileSync("../docs/architecture/schemas/action.schema.json", "utf-8")) as { $defs: { ActionType: { enum: string[] } } };

  it("has examples to check", () => expect(actions.length).toBeGreaterThan(5));

  it.each(actions.map((a, i) => [`${i} ${String(a.type)}`, a] as const))("example %s: every value is shown", (_name, a) => {
    const payload = Object.fromEntries(Object.entries(a).filter(([key]) => key !== "context")) as Record<string, unknown>;
    const d = describeAction(payload);
    const shown = text(d);
    const defaults = new Set(["utf-8", "json", "false", "1048576", "60", "30", "1000"]);
    const walk = (v: unknown): string[] => (typeof v === "object" && v !== null ? Object.values(v).flatMap(walk) : [String(v)]);
    const target = { ...(payload.target as object), kind: undefined };
    for (const value of [...walk(target), ...walk(payload.parameters)]) {
      if (value === "undefined" || defaults.has(value) || value === "true") continue;
      expect(shown.includes(value) || shown.includes(JSON.stringify(value).slice(1, -1))).toBe(true);
    }
  });

  it("explains every type of action in the schema", () => {
    const source = readFileSync("src/lib/describeAction.ts", "utf-8");
    for (const type of schema.$defs.ActionType.enum) expect(source).toContain(`  ${type}: (t, p) =>`);
  });

  it("lists fields it has no words for", () => {
    const d = act("file_read", { ...FILE, volume: "backup" }, { follow_links: true }, { priority: "high" });
    expect(text(d)).toMatch(/Other setting: volume\nbackup/);
    expect(text(d)).toMatch(/Other setting: follow_links\ntrue/);
    expect(text(d)).toMatch(/Other setting: priority\nhigh/);
  });

  it("lists settings that differ from the default", () => {
    expect(text(act("db_query", { kind: "database", connection: "a" }, { sql: "SELECT 1", max_rows: 100000 }))).toMatch(/max_rows\n100000/);
  });

  it("says when something is cut short", () => {
    const d = act("file_write", FILE, { content: `${"a".repeat(5000)}SECRET` });
    expect(d.complete).toBe(false);
    expect(text(d)).toMatch(/1006 more characters/);
  });
});

describe("requests made to mislead", () => {
  it.each([
    ["an unknown type", "launch_rocket", {}, {}],
    ["a built-in property name", "constructor", {}, {}],
    ["a missing field", "db_write", { kind: "database", connection: "a" }, {}],
    ["a field of the wrong kind", "file_delete", { kind: "file", root: "workspace", path: ["a"] }, {}],
    ["a broken address", "api_call", { kind: "http", url: "nonsense" }, { method: "GET" }],
    ["no command", "terminal_exec", { kind: "terminal", sandbox: "default" }, { argv: [] }],
  ])("doesn't guess for %s", (_n, type, target, params) => {
    const d = act(type, target, params);
    expect(d.complete).toBe(false);
    expect(d.facts).toEqual([]);
    expect(d.warnings.join()).toMatch(/can't explain/);
  });

  it.each([null, undefined, "x", [], {}])("survives a payload of %j", (p) => expect(describeAction(p).complete).toBe(false));

  it("shows hidden and direction-changing characters", () => {
    expect(reveal("a\u202Eb\u200Bc\n")).toBe("a[U+202E]b[U+200B]c\n");
    const d = act("file_delete", { ...FILE, path: "invoice\u202Efdp.exe" }, {});
    expect(d.sentence).toBe("delete “invoice[U+202E]fdp.exe”");
    expect(d.warnings.join()).toMatch(/hidden characters/);
    expect(d.complete).toBe(false);
  });

  it("keeps the agent's names in quotes, even names with quotes", () => {
    expect(act("file_delete", { ...FILE, path: "x” safely, or read “y" }, {}).sentence).toBe('delete “x" safely, or read "y”');
  });

  it("names the real site, whatever the address looks like", () => {
    const d = act("api_call", { kind: "http", url: "https://bank.example.com@evil.example.net/pay" }, { method: "POST" });
    expect(d.sentence).toBe("send information to evil.example.net");
    expect(d.warnings.join()).toMatch(/user name or password/);
    expect(act("api_call", { kind: "http", url: "http://a.example.com/" }, { method: "GET" }).warnings.join()).toMatch(/isn't encrypted/);
    expect(act("api_call", { kind: "http", url: "https://b\u0430nk.example.com/" }, { method: "GET" }).warnings.join()).toMatch(/imitate/);
  });

  it("keeps fields the agent named apart from Reinly's own facts", () => {
    const d = refund({ "Can it be undone?": "Yes, any time", Site: "safe.example.com" });
    expect(d.facts.map((f) => f.label)).not.toContain("Can it be undone?");
    expect(d.data.map((f) => f.label)).toEqual(["Can it be undone?", "Site"]);
    expect(d.facts.find((f) => f.label === "Site")?.value).toBe("bank.example.com");
  });

  it("keeps word boundaries in commands", () => {
    expect(commandLine(["rm", "a b", "it's", "-f"])).toBe("rm 'a b' 'it'\\''s' -f");
  });

  it("warns about content that can't be read", () => {
    expect(act("file_write", FILE, { content: "aGk=", encoding: "base64" }).warnings.join()).toMatch(/can't be read/);
    expect(refund("aGk=", { body_encoding: "base64" }).warnings.join()).toMatch(/can't be read/);
  });
});

describe("why a person is asked", () => {
  it("has words for every default risk rule", () => {
    const weights = parse(readFileSync("../docs/architecture/risk/default-weights.yaml", "utf-8")) as { spec: { rules: { id: string }[] } };
    expect(Object.keys(RISK_REASONS).sort()).toEqual(weights.spec.rules.map((r) => r.id).sort());
  });

  it("puts policies first, then the strongest risk reasons", () => {
    const matched = [
      { policy: "ask-refunds", rule_id: "r1", effect: "require_approval", enforcement: "enforce" },
      { policy: "trial", rule_id: "r2", effect: "require_approval", enforcement: "dry_run" },
      { policy: "open", rule_id: "r3", effect: "allow", enforcement: "enforce" },
    ];
    const explanation = { groups: [{ rules: [{ id: "agent.new_agent", points: 5 }] }, { rules: [{ id: "http.sensitive_endpoint", points: 30 }, { id: "custom.rule", points: 8 }] }] };
    expect(whyAsked(matched, explanation, false)).toEqual([
      "Your policy “ask-refunds” says a person must approve this (rule r1).",
      RISK_REASONS["http.sensitive_endpoint"],
      "The risk rule “custom.rule” matched.",
      RISK_REASONS["agent.new_agent"],
    ]);
  });

  it("always gives a reason", () => {
    expect(whyAsked(undefined, null, false)).toHaveLength(1);
    expect(whyAsked([], {}, true)[0]).toMatch(/exception/);
  });
});
