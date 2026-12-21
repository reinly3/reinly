import { describe, expect, it } from "vitest";

import { emptyPolicy, emptyRule, formProblems, fromYaml, toYaml, type FormPolicy } from "./policyForm";

const sample: FormPolicy = {
  name: "protect-billing",
  description: "Billing data needs a human.",
  enforcement: "dry_run",
  priority: 300,
  roles: ["developer"],
  rules: [
    {
      id: "deny-billing-delete",
      description: "",
      effect: "deny",
      actions: ["file_delete", "db_write"],
      resources: ["file:workspace:billing/**", "database:billing"],
      exclude: ["file:workspace:billing/tmp/**"],
      message: "Billing data can't be deleted by agents.",
      flagged: false,
      minApprovers: 1,
      ttlMinutes: 30,
      forbidOwner: false,
    },
    {
      id: "approve-billing-writes",
      description: "Writes need two people.",
      effect: "require_approval",
      actions: ["file_write"],
      resources: ["file:workspace:billing/**"],
      exclude: [],
      message: "",
      flagged: true,
      minApprovers: 2,
      ttlMinutes: 15,
      forbidOwner: true,
    },
  ],
};

describe("policy form", () => {
  it("round-trips through YAML", () => {
    const yaml = toYaml(sample);
    expect(yaml).toContain("kind: Policy");
    expect(yaml).toContain("enforcement: dry_run");
    const back = fromYaml(yaml);
    expect(back).toEqual({ form: sample });
  });

  it("leaves defaults out of the YAML", () => {
    const yaml = toYaml({ ...emptyPolicy(), name: "p", rules: [{ ...emptyRule(), actions: ["git_push"] }] });
    expect(yaml).not.toContain("approval:");
    expect(yaml).not.toContain("enforcement:");
    expect(yaml).not.toContain("scope:");
  });

  it.each([
    ["a Role", "apiVersion: reinly.dev/v1\nkind: Role\nmetadata: {name: r}\nspec: {permissions: []}\n", /Roles stay in YAML/],
    ["a match the form can't show", "kind: Policy\nmetadata: {name: p}\nspec:\n  rules:\n    - {id: r, effect: deny, actions: [db_write], match: {sql_statements: [DELETE]}}\n", /sql_statements/],
    ["agent scoping", "kind: Policy\nmetadata: {name: p}\nspec:\n  scope: {agents: [agt_01JFAKEAGENT00000000000000]}\n  rules: []\n", /scope a policy by role/],
    ["two documents", "kind: Policy\n---\nkind: Policy\n", /one document/],
    ["broken YAML", "kind: [Policy\n", /doesn't parse/],
  ])("refuses %s instead of dropping it", (_label, source, reason) => {
    const result = fromYaml(source);
    expect("unsupported" in result && result.unsupported).toMatch(reason);
  });

  it("points at problems before the server does", () => {
    const problems = formProblems({
      ...emptyPolicy(),
      name: "Bad Name",
      rules: [
        { ...emptyRule(), id: "dup", resources: ["/etc/passwd"] },
        { ...emptyRule(), id: "dup", actions: ["file_read"] },
      ],
    });
    expect(problems.join("\n")).toMatch(/Name:/);
    expect(problems.join("\n")).toMatch(/used twice/);
    expect(problems.join("\n")).toMatch(/pick at least one action/);
    expect(problems.join("\n")).toMatch(/isn't a resource pattern/);
    expect(formProblems(sample)).toEqual([]);
  });
});
