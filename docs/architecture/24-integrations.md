# 24. Integrations: Slack approvals, SIEM export, SSO (Phase 17)

Status: beta (17.9–17.11). Code: `backend/src/reinly_server/integrations/` and `auth/oidc.py`, migration 0013. SSO is described in [13-sso-oidc.md](13-sso-oidc.md). All three are configured per deployment with `REINLY_*` settings. A half-configured integration is refused at startup in every environment.

## 1. Slack approvals (17.9)

| Setting | |
|---|---|
| `REINLY_SLACK_BOT_TOKEN` | Bot token. Scopes: `chat:write`, `users:read`, `users:read.email` |
| `REINLY_SLACK_SIGNING_SECRET` | From the Slack app's *Basic information* page |
| `REINLY_SLACK_CHANNEL` | Channel ID the approvals go to (invite the bot) |
| `REINLY_SLACK_TENANT_ID` | The one tenant whose approvals are posted and who can decide from this workspace |

In the Slack app, set the *Interactivity* request URL to `https://<api>/v1/integrations/slack/interactions`.

**What gets posted.** A worker posts each pending approval once. The message shows the agent, the action type, the target and the risk, never the action's parameters. It has Approve, Reject and "Open in Reinly" buttons. When the approval is decided, expires or is cancelled, the message is rewritten with the outcome.

**Flagged (HIGH) approvals have no Approve button.** They need the typed confirmation phrase, which a button can't supply. A forged approve press is refused by the same check the dashboard uses.

**What a button press must pass.** Approvals are on the decision path, so every step fails closed. If any check fails, no vote is recorded and the person gets a private reply saying why.

1. **The request must come from Slack.** The signature must be a valid HMAC-SHA256 of `v0:<timestamp>:<body>`, and the timestamp must be at most 5 minutes old.
2. **The Slack user must be a real Reinly decider.** Their email is read from their Slack profile with `users.info`. It must belong to an active approver or super admin in the configured tenant. If the profile can't be read, nothing is recorded.
3. **The vote goes through `ApprovalService.vote`, the same code the dashboard uses.** That covers role, self-approval, double votes, expiry and the action-hash binding. An approved gateway action set to auto-run is executed, as from the dashboard.
4. **The reply goes only to `hooks.slack.com`.** Other `response_url` hosts are ignored.

## 2. SIEM export of the audit log (17.10)

The audit log holds every proposal, decision, approval, kill switch event, login and configuration change. A worker exports it to:

| Destination | Settings | Format |
|---|---|---|
| HTTPS (Splunk HEC, Elastic, a log pipeline, any webhook) | `REINLY_SIEM_HTTP_URL`, `REINLY_SIEM_HTTP_SECRET`, optional `REINLY_SIEM_HTTP_AUTHORIZATION` | `POST {"entries": [...]}`, up to `REINLY_SIEM_BATCH_SIZE` entries per request. Signed like the other webhooks: `X-Reinly-Event: audit.batch`, `X-Reinly-Timestamp`, `X-Reinly-Signature: sha256=HMAC(secret, "<timestamp>.<body>")` |
| Syslog | `REINLY_SIEM_SYSLOG_ADDRESS` (`host:port`) and `REINLY_SIEM_SYSLOG_PROTOCOL`: `tls` (required outside local/test), `tcp` or `udp` | RFC 5424, one message per entry. Facility authpriv; severity warning for refusals, stops and failures, notice for everything else. MSGID is the event type. The message body is the entry as JSON. TCP and TLS use octet-counted framing (RFC 6587 / 5425) |

Each entry contains `id`, `occurred_at`, `tenant_id`, `event_type`, the actor, the subject, `request_id`, `data` (already redacted when it was written), `chain_index` and `hash`.

How delivery works:

- **Only sealed entries are exported,** in id order, so the SIEM can check them against Reinly's hash chain. The cursor never passes an entry that isn't sealed yet, so nothing is skipped while the sealer catches up.
- **Delivery is at least once.** Each destination has a cursor in `export_cursors`, which advances only after the destination accepts a batch. After a failure the same batch is sent again: a duplicate is possible, a gap is not. Replicas share the work through `SKIP LOCKED`.
- **Progress is visible.** Super admins can see each destination's progress and its last error at `GET /v1/integrations/status`.
- **The SIEM never affects decisions.** Exporting is observation only.

## 3. SSO (17.11)

See [13-sso-oidc.md](13-sso-oidc.md). The settings are:

- **Required:** `REINLY_OIDC_ISSUER`, `REINLY_OIDC_CLIENT_ID`, `REINLY_OIDC_CLIENT_SECRET` and `REINLY_OIDC_REDIRECT_URI`. The redirect URI is this API's `/v1/admin/auth/oidc/callback`, exactly as registered at the IdP.
- **Optional:** `REINLY_OIDC_ALLOWED_EMAIL_DOMAINS`, `REINLY_OIDC_GROUP_CLAIM` with `REINLY_OIDC_GROUP_ROLE_MAP` (JSON, e.g. `{"reinly-approvers": "approver"}`), `REINLY_OIDC_JIT_TENANT_ID`, `REINLY_OIDC_REQUIRE_SSO` with `REINLY_OIDC_BREAK_GLASS_EMAILS`, and `REINLY_OIDC_LABEL`.
- **Also needed:** `REINLY_DASHBOARD_URL`, so the callback can send the browser back to the dashboard.
