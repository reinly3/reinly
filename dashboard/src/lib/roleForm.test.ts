import { readFileSync } from "node:fs";

import { parse } from "yaml";
import { describe, expect, it } from "vitest";

import { describeRule, emptyPolicy, emptyRule, formProblems, fromYaml, nextRule, toYaml } from "./policyForm";
import { TEMPLATES } from "./policyTemplates";
import { fromPattern, KINDS, NAME, RESOURCE, suggestName, toPattern } from "./resources";
import { describeRole, emptyRole, roleFromYaml, roleProblems, roleToYaml, type FormRole } from "./roleForm";

const role: FormRole = {
  name: "report-writer",
  description: "Writes reports.",
  permissions: [
    { kind: "file", verbs: ["write", "modify"], resources: ["file:workspace:reports/**"] },
    { kind: "database", verbs: ["read"], resources: ["database:*"] },
  ],
};
const roleYaml = (permissions: string, meta = "{name: r}") => `apiVersion: reinly.dev/v1\nkind: Role\nmetadata: ${meta}\nspec:\n  permissions: ${permissions}\n`;

describe("resource words", () => {
  it.each([
    ["reports/", undefined, "file:workspace:reports/**"],
    ["notes/todo.txt", undefined, "file:workspace:notes/todo.txt"],
    ["https://api.example.com/**", undefined, "http:https://api.example.com/**"],
    ["database:billing", undefined, "database:billing"],
    ["app_db", "database", "database:app_db"],
    ["https://api.example.com/**", "http", "http:https://api.example.com/**"],
    ["website:main", "git", "git:website:main"],
  ] as const)("reads %s (%s) and shows it the same way", (typed, kind, pattern) => {
    expect(toPattern(typed, kind)).toBe(pattern);
    expect(toPattern(fromPattern(pattern, kind), kind)).toBe(pattern);
  });

  it.each(["file:*:**", "file:workspace:**", "file:workspace:/x", "file:workspace:a:b", "**", "http:**", "git:*:main"])("never changes the meaning of %s", (p) => {
    expect(toPattern(fromPattern(p))).toBe(p);
  });

  it("leaves unclear input for the check to flag", () => {
    expect(RESOURCE.test(toPattern("/etc/passwd"))).toBe(false);
  });

  it("agrees with the server's schema", () => {
    const schema = JSON.parse(readFileSync("../docs/architecture/schemas/policy.schema.json", "utf-8")) as {
      $defs: { Name: { pattern: string }; ResourcePattern: { pattern: string }; Permission: { properties: { verbs: { items: { enum: string[] } } } } };
    };
    expect(NAME.source).toBe(schema.$defs.Name.pattern);
    expect(RESOURCE.source).toBe(new RegExp(schema.$defs.ResourcePattern.pattern).source);
    const verbs = schema.$defs.Permission.properties.verbs.items.enum;
    for (const kind of Object.values(KINDS)) {
      expect(verbs).toEqual(expect.arrayContaining(Object.keys(kind.verbs)));
      for (const preset of kind.presets) expect(preset.pattern).toMatch(RESOURCE);
    }
  });

  it("suggests a valid name", () => {
    expect(suggestName("Approval Tester")).toBe("approval-tester");
    expect(suggestName("  -Ops_2! ")).toBe("ops-2");
    expect(suggestName("!!")).toBe("");
  });
});

describe("role form", () => {
  it("round-trips through YAML", () => {
    expect(roleFromYaml(roleToYaml(role))).toEqual({ form: role });
  });

  it("shows one permission per kind without changing what is granted", () => {
    const read = roleFromYaml(roleYaml('[{verbs: [read], resources: ["file:*:**", "database:*", "http:**"]}]'));
    expect("form" in read && read.form.permissions).toEqual([
      { kind: "file", verbs: ["read"], resources: ["file:*:**"] },
      { kind: "database", verbs: ["read"], resources: ["database:*"] },
      { kind: "http", verbs: ["read"], resources: ["http:**"] },
    ]);
  });

  it.each([
    ["a policy", "kind: Policy\n", /isn't a role/],
    ["labels", roleYaml("[]", "{name: r, labels: {a: b}}"), /labels/],
    ["every resource", roleYaml('[{verbs: [read], resources: ["**"]}]'), /can't show the resource/],
    ["a verb with no meaning", roleYaml('[{verbs: [read, execute], resources: ["file:*:**"]}]'), /no meaning for files/],
    ["unknown fields", roleYaml('[{verbs: [read], resources: ["file:*:**"], when: x}]'), /can't show/],
  ])("refuses %s instead of dropping it", (_label, source, reason) => {
    const result = roleFromYaml(source);
    expect("unsupported" in result && result.unsupported).toMatch(reason);
  });

  it("points at what is missing", () => {
    const blank = roleProblems(emptyRole()).join("\n");
    expect(blank).toMatch(/Name:/);
    expect(blank).toMatch(/tick at least one/);
    const nowhere = roleProblems({ ...role, permissions: [{ kind: "http", verbs: ["read"], resources: [] }] });
    expect(nowhere.join("\n")).toMatch(/say where/);
    const wrong = roleProblems({ ...role, permissions: [{ kind: "file", verbs: ["read"], resources: ["/etc/passwd"] }] });
    expect(wrong.join("\n")).toMatch(/isn't a place/);
    expect(roleProblems(role)).toEqual([]);
  });

  it("keeps an unfinished 'only these' permission in the form", () => {
    const draft: FormRole = { ...role, permissions: [{ kind: "git", verbs: ["write"], resources: [] }] };
    const back = roleFromYaml(roleToYaml(draft));
    expect("form" in back && back.form.permissions[0]?.kind).toBe("git");
    expect("form" in back && roleProblems(back.form).join()).toMatch(/say where/);
  });

  it("says in plain words what is and isn't allowed", () => {
    const { can, cannot } = describeRole(role);
    expect(can).toEqual(["Create or overwrite files and edit files (only: reports/)", "Look up data (in any database)"]);
    expect(cannot).toContain("read files");
    expect(cannot).toContain("run commands");
    expect(cannot).not.toContain("edit files");
  });
});

describe("policy form additions", () => {
  it("keeps spaces while someone is typing", () => {
    const back = fromYaml(toYaml({ ...emptyPolicy(), name: "p", description: "Billing ", rules: [{ ...emptyRule(), message: "Ask " }] }));
    expect("form" in back && back.form.description).toBe("Billing ");
    expect("form" in back && back.form.rules[0]?.message).toBe("Ask ");
  });

  it("never repeats a rule ID", () => {
    expect(nextRule([emptyRule(2)]).id).toBe("rule-3");
    expect(nextRule([emptyRule(1)]).id).toBe("rule-2");
  });

  it("refuses an expiry the server would refuse", () => {
    const at = (ttlMinutes: number) => formProblems({ ...emptyPolicy(), name: "p", rules: [{ ...emptyRule(), actions: ["file_read"], ttlMinutes }] });
    expect(at(0).join()).toMatch(/1 to 1440/);
    expect(at(1440)).toEqual([]);
  });

  it("describes a rule in plain words", () => {
    const rule = { ...emptyRule(), actions: ["file_delete"], resources: ["file:workspace:billing/**"], minApprovers: 2 };
    expect(describeRule(rule, ["developer"])).toBe(
      "When an agent with the role developer tries to delete files (only: billing/), 2 people must approve it within 30 minutes, or it doesn't run.",
    );
    expect(describeRule({ ...rule, effect: "deny", resources: [] }, [])).toBe("When any agent tries to delete files, it is blocked.");
  });
});

describe("templates", () => {
  it.each(TEMPLATES.Role.map((t) => [t.title, t.yaml]))("role %s is complete", (_t, yaml) => {
    const read = roleFromYaml(yaml);
    expect("form" in read && roleProblems(read.form)).toEqual([]);
  });
  it.each(TEMPLATES.Policy.map((t) => [t.title, t.yaml]))("policy %s is complete", (_t, yaml) => {
    const read = fromYaml(yaml);
    expect("form" in read && formProblems(read.form)).toEqual([]);
  });
  it("write only doesn't grant reading", () => {
    const yaml = TEMPLATES.Role.find((t) => t.title === "Write only")?.yaml ?? "";
    expect((parse(yaml) as { spec: { permissions: { verbs: string[] }[] } }).spec.permissions.flatMap((p) => p.verbs)).toEqual(["write", "modify"]);
  });
});
