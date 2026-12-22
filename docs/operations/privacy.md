# Data retention, deletion and privacy controls (task 18.7)

## What Reinly stores, and for how long

| Data | Where | May contain personal data or secrets? | Kept |
|---|---|---|---|
| Action parameters (the command, SQL, URL, file content an agent sent) | `actions.canonical_action.parameters` | Yes: whatever the agent put there | `REINLY_ACTION_DATA_RETENTION_DAYS` after the action finished (default **90**), then removed |
| Agent context (reasoning, labels, tool name) | `actions.context` | Possibly | Same as parameters |
| Execution result (stdout, response body excerpts) | `executions.result` | Yes | Same as parameters |
| Action record: id, agent, type, resource, hash, status, timestamps | `actions` | The resource string can name a person's file or URL | Until the tenant is deleted |
| Decisions, approvals, approver votes and reasons | `decisions`, `approvals`, `approval_decisions` | Approver id; free-text reasons | Until the tenant is deleted |
| Audit log | `audit_log` (append-only, hash-chained) | User and agent ids; redacted parameter summaries; e-mail on user creation | `REINLY_AUDIT_RETENTION_DAYS` (default 365, minimum 30), dropped by month |
| Dashboard users: e-mail, name, password hash, SSO identity | `users` | Yes | Until erased (below) |
| Login sessions: IP address, user agent | `user_sessions` | Yes | Deleted `REINLY_SESSION_RETENTION_DAYS` after expiry (default **30**) |
| LLM usage and cost | `llm_usage` | No (counts, models, prices) | Until the tenant is deleted |
| Gateway execution journal | `gateway.execution_journal` | Execution outcomes | Not yet purged automatically: see Limits |

## Automatic retention

The API runs a `privacy-retention` worker every hour (`REINLY_PRIVACY_PURGE_INTERVAL_MS`). In batches of `REINLY_PRIVACY_PURGE_BATCH`, it:

1. Finds **finished** actions (blocked, rejected, succeeded, failed or cancelled) that finished more than `REINLY_ACTION_DATA_RETENTION_DAYS` ago.
2. Replaces their parameters with `{"_purged": true}`, empties their context, and replaces their execution result with `{"_purged": true}`.
3. Writes one `privacy.action_data_purged` audit entry per tenant (count and cutoff).
4. Deletes login sessions that expired more than `REINLY_SESSION_RETENTION_DAYS` ago.

**What stays after a purge:**
- The action hash, so the approval and the audit trail still identify exactly what was decided.
- The type, resource, status, decision, approvals and timestamps.

**The database enforces the rules.** The action payload is immutable (migration 0004), and migration 0014 adds exactly one exception: a finished action's `parameters` may be replaced by `{"_purged": true}`, once, together with `parameters_purged_at`. An unfinished action can't be purged, no other field can change, and a purge can't be undone (`tests/integration/test_privacy.py`).

Set `REINLY_ACTION_DATA_RETENTION_DAYS` to empty (unset) to keep action data forever. Only do this if your own policy requires it.

To run retention by hand (a first run on an existing database, or an audit):

```bash
python -m reinly_server.privacy.cli purge          # count what would be removed
python -m reinly_server.privacy.cli purge --apply  # remove it
```

## Erasing a dashboard user (right to erasure)

```bash
python -m reinly_server.privacy.cli erase-user --tenant default --user usr_... --reason "ticket 1234"
```

This **cannot be undone**. It:

- replaces the e-mail with `erased+<id>@erased.invalid` and the name with "Erased user";
- removes the password hash and the SSO link;
- disables the account and revokes every session;
- clears the stored IP addresses and user agents of those sessions;
- writes a `user.erased` audit entry with the reason.

The user id stays, because approvals, votes and audit entries refer to it. Without the e-mail and name it is a pseudonymous id. Erasing the tenant's **last active SuperAdmin is refused**, so nobody is locked out.

**The audit log is not rewritten.** It is append-only by design and is kept for security and accountability. It may still hold the e-mail recorded when the user was created (`user.created`) until that month's partition passes `REINLY_AUDIT_RETENTION_DAYS`. Whether that is acceptable under your obligations (for example, GDPR Art. 17(3)(e) or 6(1)(f)) is for your data protection officer to decide; set the audit retention accordingly.

Agents are not people, so the agent registry is out of scope. Don't put personal names in agent names or descriptions.

## Exporting what Reinly holds about a user (right of access)

```bash
python -m reinly_server.privacy.cli export-user --tenant default --user usr_... > user.json
```

The export contains the user record, sessions (with IP and user agent), approval votes with reasons, and every audit entry where the user is the actor or the subject.

## Limits and follow-ups

- **Gateway execution journal.** The gateway has its own database role, and the API can't purge its journal. Add the same retention to the gateway (follow-up), or truncate old rows with a scheduled database job.
- **Backups** keep purged data until they expire. Keep backup retention at or below the data retention (`infra/scripts/db-backup.sh`).
- **No API or dashboard screen yet.** Erasure and export are CLI-only, because the user-management API (`/v1/admin/users`) isn't built yet.
