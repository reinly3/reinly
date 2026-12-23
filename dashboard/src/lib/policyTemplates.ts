/** Starting points for new roles and policies (13.6.6). Each one is a complete, valid document. */
import { emptyPolicy, emptyRule, toYaml, type FormRule } from "./policyForm";
import { emptyRole, roleToYaml, type FormRole } from "./roleForm";

export interface Template {
  title: string;
  blurb: string;
  yaml: string;
}

const WORKSPACE = ["file:workspace:**"];
const role = (form: FormRole) => roleToYaml(form);
const policy = (name: string, description: string, rule: Partial<FormRule>) =>
  toYaml({ ...emptyPolicy(), name, description, rules: [{ ...emptyRule(), ...rule }] });

export const BLANK = { Role: roleToYaml(emptyRole()), Policy: toYaml(emptyPolicy()) };

export const TEMPLATES: Record<"Role" | "Policy", Template[]> = {
  Role: [
    {
      title: "Read only",
      blurb: "Can look at files, but not change them.",
      yaml: role({ name: "file-reader", description: "Can read files in the workspace.", permissions: [{ kind: "file", verbs: ["read"], resources: WORKSPACE }] }),
    },
    {
      title: "Write only",
      blurb: "Can create and edit files, but not read them.",
      yaml: role({ name: "file-writer", description: "Can write files in the workspace, not read them.", permissions: [{ kind: "file", verbs: ["write", "modify"], resources: WORKSPACE }] }),
    },
    {
      title: "Coding agent",
      blurb: "Works on files, runs commands and commits.",
      yaml: role({
        name: "coding-agent",
        description: "Edits the workspace, runs commands and commits. It can't delete files or push.",
        permissions: [
          { kind: "file", verbs: ["read", "write", "modify"], resources: WORKSPACE },
          { kind: "terminal", verbs: ["execute"], resources: ["terminal:default"] },
          { kind: "git", verbs: ["write"], resources: ["git:*:**"] },
        ],
      }),
    },
  ],
  Policy: [
    {
      title: "Ask before deleting",
      blurb: "A person approves every file deletion.",
      yaml: policy("ask-before-deleting", "A person approves every file deletion.", { id: "ask-delete", actions: ["file_delete"] }),
    },
    {
      title: "Ask before running commands",
      blurb: "A person approves every command.",
      yaml: policy("ask-before-commands", "A person approves every command.", { id: "ask-command", actions: ["terminal_exec"] }),
    },
    {
      title: "Protect a folder",
      blurb: "Agents can't change what's inside it.",
      yaml: policy("protect-folder", "Agents can't change anything in this folder.", {
        id: "block-changes",
        effect: "deny",
        actions: ["file_write", "file_modify", "file_delete"],
        resources: ["file:workspace:important/**"],
        message: "This folder is protected.",
      }),
    },
  ],
};
