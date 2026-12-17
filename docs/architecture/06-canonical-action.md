# 2.2.2 — Canonical Action Schema

Status: DRAFT for design review (M1).

The **canonical action** is the one format every agent action is expressed in, whatever framework produced it. Policies, risk rules, approvals, the audit log and the gateway all work on it.

- JSON Schema: [`schemas/action.schema.json`](schemas/action.schema.json) (JSON Schema 2020-12)
- Valid and invalid examples: [`schemas/examples/actions.valid.json`](schemas/examples/actions.valid.json), [`schemas/examples/actions.invalid.json`](schemas/examples/actions.invalid.json)
- Golden hash vectors: [`schemas/examples/hash-vectors.json`](schemas/examples/hash-vectors.json)
- Reference implementation: [`scripts/canonical_hash.py`](../../scripts/canonical_hash.py)

## 1. Structure

```json
{
  "schema_version": "1.0",
  "type": "file_write",
  "target":     { "kind": "file", "root": "workspace", "path": "notes/todo.md" },
  "parameters": { "content": "- ship M1\n", "create_dirs": true },
  "context":    { "framework": "langchain", "tool_name": "write_file", "session_id": "s-42" }
}
```

| Field | Meaning | Hashed? | Trusted? |
|---|---|---|---|
| `schema_version` | Always `"1.0"` for now | yes | — |
| `type` | One of 11 action types (below) | yes | validated |
| `target` | *What* is acted on. Resources are referenced by **registered name** (file root, sandbox, connection, repo, credential), never by secret | yes | validated + normalised |
| `parameters` | *How*, specific to each type | yes | validated; defaults filled in |
| `context` | Framework, tool name, session, delegation chain, the agent's own explanation | **no** | **untrusted**, informational only |

Added by the server, never accepted from the agent: `tenant_id`, `agent_id` (from the authenticated identity), `action_id` (`act_` + ULID), `received_at`, `action_hash`.

The proposal request (`POST /v1/actions`) wraps the action in an envelope: `{action, enforcement, wait_seconds, auto_execute_on_approval, idempotency_key}`. See `api/openapi.yaml`.

## 2. Action types

Schedule 5.1.3 lists ten types. This design adds **`git_push`**, separate from `git_commit`, because pushing changes something outside the sandbox and is much riskier than a local commit.

| Type | Target kind | Key parameters | RBAC verb |
|---|---|---|---|
| `file_read` | `file` (root + relative path) | `encoding`, `max_bytes` | read |
| `file_write` | `file` | `content`, `encoding`, `overwrite`, `create_dirs` | write |
| `file_modify` | `file` | `patch` (unified diff) | modify |
| `file_delete` | `file` | `recursive` | delete |
| `terminal_exec` | `terminal` (sandbox profile) | `argv` **or** `shell`, `cwd`, `env`, `stdin`, `timeout_seconds` | execute |
| `db_query` | `database` (connection name) | `sql`, `params`, `max_rows`, `timeout_seconds` | read |
| `db_write` | `database` | same | write |
| `api_call` | `http` (URL) | `method`, `headers` (no auth headers), `body`, `body_encoding`, `credential_ref` | read for GET/HEAD/OPTIONS, write otherwise |
| `git_commit` | `git` (repo name) | `branch`, `message`, `paths` | write |
| `git_push` | `git` | `branch`, `remote`, `force` | execute |
| `other` | `other` (free-form resource) | `operation`, `arguments` | execute |

`other` lets teams govern tools that have no specific type yet, such as MCP tools (`resource: "mcp://slack/post_message"`). It has a high base risk, and in the MVP it can only run in advisory mode because there's no generic executor.

## 3. Normalisation (server side, before policy, risk and hashing)

| What | Rule | Why |
|---|---|---|
| File paths | Relative to the named root; `\` → `/`; collapse `.`, `..` and `//`; reject absolute paths, NUL bytes, and anything escaping the root | One spelling per file, so policies and hashes can't be dodged (T-05) |
| File paths at execution | The gateway also resolves symlinks inside the root and refuses targets that end up outside it | TOCTOU (T-06) |
| URLs | Lower-case scheme and host; drop default ports; drop the fragment; reject credentials in the URL; keep path and query exactly | Host policies match reliably |
| Header names | Lower-cased | HTTP header names are case-insensitive |
| Parameters | Schema defaults filled in (`{}` ≡ `{"recursive": false}`) | Equivalent actions get the same hash |
| Commands | `argv` kept as given. A `shell` string is **not** rewritten, but it is tokenised for risk analysis (`07-risk-model.md`). | Rewriting shell strings is error-prone; keeping them verbatim means the approver sees exactly what runs |
| SQL | Kept verbatim; parsed (not rewritten) for risk analysis | Same |

The hash vectors file shows this working: `file_read_simple` and `file_read_equivalent_path_and_defaults` (path `./src/../src//app.py`, explicit defaults, different context) produce the **same** hash.

## 4. Hashing

As fixed in ADR-0006:

```
hashed_payload = { schema_version, tenant_id, agent_id, type, target(normalised), parameters(with defaults) }
action_hash    = "sha256:" + hex( SHA-256( JCS(hashed_payload) ) )      # RFC 8785
```

## 5. Limits

- Total action size ≤ **1 MiB** serialised (`413 ACTION_TOO_LARGE`). Larger file writes need a future upload/blob mechanism (post-MVP).
- String limits are set per field in the schema (for example, SQL ≤ 64 KiB, shell ≤ 16 KiB).
- `context.agent_reasoning` ≤ 4,000 characters, stored and shown as untrusted text.

## 6. Storage and redaction

- `actions.canonical_action` (JSONB) stores the **normalised** action, which is needed to execute it and to re-verify the hash.
- Secrets should never be in actions, because credentials are referenced by name. As defence in depth, the **audit log and API responses for listing/feeds** run the redaction filter (5.2.6) over `parameters` (patterns such as `password=`, `AKIA…`, `ghp_…`, bearer tokens). The **stored canonical action is not redacted**, because it must be executable and hashable. Access to it is limited to the gateway and to users who can see action details (Approver, SuperAdmin, Auditor).

## 7. Versioning

`schema_version` changes only for breaking changes. Adding an optional parameter with a default is **not** breaking for validation, but it **does** change hashes of new actions (defaults are hashed). That is fine, because hashes only need to be stable for the life of one action. Golden vectors are regenerated in the same PR as such a change.
