/**
 * Plain words for action types, verbs and resource patterns (13.6.6).
 *
 * The API speaks in patterns such as `file:workspace:reports/**`. People using the forms see
 * and type `reports/`. Every translation here round-trips; a pattern that wouldn't is shown
 * unchanged, so the form never alters what a document means.
 */
export const NAME = /^[a-z0-9][a-z0-9-]{0,62}$/;
export const RESOURCE = /^(file:[^:]+:.+|terminal:.+|database:.+|http:https?:\/\/.+|http:\*\*|git:[^:]+(:.+)?|other:.+|\*\*)$/;

export type Verb = "read" | "write" | "modify" | "delete" | "execute";
export type Kind = "file" | "terminal" | "database" | "http" | "git" | "other";

interface KindInfo {
  label: string;
  /** Only the verbs the server ever checks for this kind (08-policy-language.md §3). */
  verbs: Partial<Record<Verb, string>>;
  /** Ready-made answers to "where?". Anything else is "only these". */
  presets: { pattern: string; label: string }[];
  someLabel: string;
  someHint: string;
  placeholder: string;
}

export const KINDS: Record<Kind, KindInfo> = {
  file: {
    label: "Files",
    verbs: { read: "Read files", write: "Create or overwrite files", modify: "Edit files", delete: "Delete files" },
    presets: [
      { pattern: "file:workspace:**", label: "Anywhere in the workspace" },
      { pattern: "file:*:**", label: "Anywhere, including outside the workspace" },
    ],
    someLabel: "Only these folders or files",
    someHint: "One per line. End a folder with a slash.",
    placeholder: "reports/\nnotes/todo.txt",
  },
  terminal: {
    label: "Commands",
    verbs: { execute: "Run commands" },
    presets: [
      { pattern: "terminal:default", label: "In the default sandbox" },
      { pattern: "terminal:*", label: "In any sandbox" },
    ],
    someLabel: "Only these sandboxes",
    someHint: "One sandbox name per line.",
    placeholder: "build",
  },
  database: {
    label: "Databases",
    verbs: { read: "Look up data", write: "Change data" },
    presets: [{ pattern: "database:*", label: "In any database" }],
    someLabel: "Only these databases",
    someHint: "One database name per line.",
    placeholder: "app_db",
  },
  http: {
    label: "Websites and APIs",
    verbs: { read: "Fetch information", write: "Send or change information" },
    presets: [{ pattern: "http:**", label: "On any website or API" }],
    someLabel: "Only these addresses",
    someHint: "One address per line. End with /** to include everything under it.",
    placeholder: "https://api.example.com/**",
  },
  git: {
    label: "Git",
    verbs: { write: "Commit changes", execute: "Push changes" },
    presets: [{ pattern: "git:*:**", label: "In any repository and branch" }],
    someLabel: "Only these repositories or branches",
    someHint: "One per line, as repository:branch.",
    placeholder: "website:drafts/**",
  },
  other: {
    label: "Other tools",
    verbs: { execute: "Use other tools" },
    presets: [{ pattern: "other:**", label: "Any other tool" }],
    someLabel: "Only these tools",
    someHint: "One tool name per line.",
    placeholder: "crm:contacts",
  },
};

export const KIND_LIST = Object.keys(KINDS) as Kind[];

export const ACTION_LABELS: Record<string, string> = {
  file_read: "Read files",
  file_write: "Create or overwrite files",
  file_modify: "Edit files",
  file_delete: "Delete files",
  terminal_exec: "Run commands",
  db_query: "Look up data in a database",
  db_write: "Change data in a database",
  api_call: "Call a website or API",
  git_commit: "Commit to Git",
  git_push: "Push to Git",
  other: "Use any other tool",
  "file_*": "Do anything with files",
  "db_*": "Do anything with databases",
  "git_*": "Do anything with Git",
  "*": "Do anything at all",
};

/** What someone typed -> the pattern the API stores. Unclear input is left alone so the check can flag it. */
export function toPattern(text: string, kind?: Kind): string {
  const t = text.trim();
  if (!t) return t;
  if (kind && kind !== "file") return t.startsWith(`${kind}:`) && RESOURCE.test(t) ? t : `${kind}:${t}`;
  if (RESOURCE.test(t)) return t;
  if (/^https?:\/\//.test(t) && !kind) return `http:${t}`;
  if (t.startsWith("/") || t.includes(":")) return t;
  return `file:workspace:${t}${t.endsWith("/") ? "**" : ""}`;
}

/** The pattern -> the short text to show, or the pattern itself if the short text would be read back differently. */
export function fromPattern(pattern: string, kind?: Kind): string {
  let short = pattern;
  if (kind && kind !== "file") short = pattern.replace(`${kind}:`, "");
  else if (pattern.startsWith("file:workspace:")) short = pattern.slice("file:workspace:".length).replace(/\/\*\*$/, "/");
  else if (!kind && /^http:https?:\/\//.test(pattern)) short = pattern.slice("http:".length);
  return short && toPattern(short, kind) === pattern ? short : pattern;
}

export function joinWords(items: string[], word: "and" | "or"): string {
  return items.length < 2 ? (items[0] ?? "") : `${items.slice(0, -1).join(", ")} ${word} ${items[items.length - 1]}`;
}

export function lowerFirst(text: string): string {
  return text.charAt(0).toLowerCase() + text.slice(1);
}

/** "Approval Tester" -> "approval-tester". Empty when nothing usable is left. */
export function suggestName(text: string): string {
  return text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+/, "").slice(0, 63).replace(/-+$/, "");
}
