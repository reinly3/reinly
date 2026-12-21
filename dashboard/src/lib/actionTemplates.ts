/** Example actions for the policy simulator (13.6.4); valid against action.schema.json. */
export const ACTION_TEMPLATES: Record<string, Record<string, unknown>> = {
  file_read: { type: "file_read", target: { kind: "file", root: "workspace", path: "src/app.py" }, parameters: {} },
  file_write: { type: "file_write", target: { kind: "file", root: "workspace", path: "src/app.py" }, parameters: { content: "print('hi')\n", overwrite: true } },
  file_modify: { type: "file_modify", target: { kind: "file", root: "workspace", path: "src/app.py" }, parameters: { patch: "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-x\n+y\n" } },
  file_delete: { type: "file_delete", target: { kind: "file", root: "workspace", path: "build" }, parameters: { recursive: true } },
  terminal_exec: { type: "terminal_exec", target: { kind: "terminal", sandbox: "default" }, parameters: { argv: ["pytest", "-q"] } },
  db_query: { type: "db_query", target: { kind: "database", connection: "app_db" }, parameters: { sql: "SELECT id FROM users LIMIT 10" } },
  db_write: { type: "db_write", target: { kind: "database", connection: "app_db" }, parameters: { sql: "DELETE FROM sessions WHERE expires_at < now()" } },
  api_call: { type: "api_call", target: { kind: "http", url: "https://api.example.com/v1/tickets" }, parameters: { method: "POST" } },
  git_commit: { type: "git_commit", target: { kind: "git", repo: "app" }, parameters: { branch: "main", message: "Fix typo" } },
  git_push: { type: "git_push", target: { kind: "git", repo: "app" }, parameters: { branch: "main" } },
  other: { type: "other", target: { kind: "other", resource: "crm:contacts" }, parameters: { operation: "export" } },
};

export function template(type: string): string {
  return JSON.stringify({ schema_version: "1.0", ...(ACTION_TEMPLATES[type] ?? ACTION_TEMPLATES.file_read) }, null, 2);
}
