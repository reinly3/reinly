# Threat model v1.0 and mitigation tracking (task 18.1)

- **Status:** v1.0, 2026-12-22. It replaces the draft in `docs/requirements/08-threat-model.md` as the working record. The draft keeps the method, the assets (AS-1 to AS-8), the trust boundaries (TB1 to TB5) and the attackers (AT-1 to AT-5), which are unchanged.
- **What changed since the draft:**
  - Every threat now records what is built, where it is built, which test proves it, and what is still open.
  - New threats T-27 to T-34 cover what Phases 13–17 added: the dashboard, cost budgets, SSO, Slack, SIEM export and the MCP proxy. They also cover two bugs found in Phase 17 and 18.
- **How to keep it current:**
  - Any PR that adds a trust boundary, a credential or an endpoint updates this file.
  - A threat is **Mitigated** only when a test in CI proves the mitigation.
  - **Partial** means part of the mitigation is built.
  - **Open** means it is planned but not built.
  - **Accepted** means the risk is consciously left as it is, with the reason.

## 1. Mitigation tracking

The tests column names test functions. Unless a path is given, they live in `backend/tests/integration/`.

### 1.1 Bypass

| ID | Threat | Status | Built in | Proved by | Open items |
|---|---|---|---|---|---|
| T-01 | Agent calls a protected resource directly | **Partial** | Gateway holds credentials (`reinly_gateway/vault.py`); execution only with a signed single-use token (ADR-0005) | `test_gateway.py`: `test_valid_token_runs_once_and_replay_is_refused`, `test_vault_stores_encrypted_credentials` | Network isolation is a deployment property: covered by the reference deployment (18.17) and the pen test (18.2, human) |
| T-02 | Agent uses credentials already in its environment | **Open** | Deployment guidance only | — | SDK startup warning for common credential env vars (19.7) |
| T-03 | Forged or reused execution token | **Mitigated** | Ed25519 tokens bound to the action hash, single use (`tokens/execution.py`, `gateway.consumed_tokens`) | `test_forged_or_mismatched_tokens_are_refused`, `test_valid_token_runs_once_and_replay_is_refused` | — |
| T-04 | Dangerous action split into harmless-looking pieces | **Partial** | Rate and history risk features, anomaly detection (Phase 16) | `tests/unit/test_risk.py`, `test_analytics.py` | Cross-action correlation, e.g. a command built across several file writes |
| T-05 | Disguised action (obfuscation, alternate spellings) | **Mitigated for shell commands; partial elsewhere** | Shell parser shared by risk and policy (`actions/shell.py`); deny/approval rules also match normalised commands (**ADR-0008, new**); obfuscation markers are high risk | `tests/unit/test_shell_evasion.py` (30 root-delete variants), `test_prompt_injection.py::test_destructive_variants_are_blocked_end_to_end` | Equivalent normalisation for SQL (comments, case, quoting) and for HTTP paths (encoding). `find / -delete` and `xargs` forms are HIGH risk but not denied by the default pack |
| T-06 | Time of check / time of use (target changes after the decision) | **Mitigated** | Gateway re-validates target and payload hash at execution | `test_a_payload_tampered_in_the_database_is_refused`, `test_an_action_not_in_executing_state_is_refused` | Symlink re-resolution is covered by the gateway unit tests; include it in the pen test |

### 1.2 Prompt injection and manipulation

| ID | Threat | Status | Built in | Proved by | Open items |
|---|---|---|---|---|---|
| T-07 | Injected content makes the agent attempt harmful actions | **Mitigated (impact)** | Decisions depend only on the canonical action, never on agent text | `test_prompt_injection.py` (whole suite) | Detecting the injection itself is out of scope (§3) |
| T-08 | Agent "talks the governance layer into it" | **Mitigated** | No LLM in the decision path. `context` is informational only, never hashed and never decides. Unknown fields are refused. The dashboard labels agent text as untrusted | `test_injected_text_does_not_change_a_deny`, `test_injected_text_does_not_lower_a_flagged_approval`, `test_injected_text_does_not_grant_a_missing_permission`, `test_comments_in_a_command_are_not_instructions`, `test_forged_decision_fields_are_refused`; `dashboard/src/test/flows.test.tsx` (untrusted label) | If an LLM scorer is ever added (bounded by `ML_BOUND`), re-run this suite against it |
| T-09 | Approval fatigue | **Partial** | Flagged approvals need typed confirmation; approval analytics (Phase 16); **cap on one agent's pending approvals** (18.14) | `test_flagged_approval_needs_confirmation_and_no_owner`, `test_quotas.py::test_pending_approvals_are_capped_per_agent` | Threshold calibration (7.2.8, human) |
| T-10 | Misleading approval request | **Mitigated** | The approver sees a description Reinly derives from the canonical payload, with the exact payload one click away (ADR-0009, proposed; `describeAction.test.ts`); the approval is bound to its hash. Slack messages carry no parameters and link to the dashboard | `test_medium_risk_creates_a_bound_approval`, `test_pending_approvals_are_posted_once_without_parameters` (#94) | — |

### 1.3 Replay, tampering and identity

| ID | Threat | Status | Built in | Proved by | Open items |
|---|---|---|---|---|---|
| T-11 | Replay of an approved action | **Mitigated** | Approvals and tokens are single use; idempotency keys | `test_an_approval_is_used_once`, `test_valid_token_runs_once_and_replay_is_refused` | — |
| T-12 | Payload swapped after approval | **Mitigated** | Hash checked at execution | `test_a_payload_changed_after_approval_is_refused` | — |
| T-13 | Stolen or leaked agent API key | **Partial** | Keys stored as HMAC; 15-minute tokens; revocation takes effect immediately; rotation with overlap; **mutual TLS option** (18.6): with `REINLY_TLS_CLIENT_AUTH=required` a key is useless without an agent certificate from your CA | `test_revoked_key_stops_working_immediately`, `test_rotation_with_and_without_overlap`, `tests/unit/test_tls.py::test_mutual_tls_admits_only_clients_with_a_certificate_from_the_ca`, `sdk-python/tests/unit/test_tls.py` | Binding a certificate to one agent (needs an ADR on proxy-forwarded certificates); new-source-IP alert; key prefix clash with Stripe (secrets audit F-4) |
| T-14 | Agent impersonates another agent | **Mitigated** | Identity comes only from the credential; agent tokens and admin tokens are not interchangeable | `test_agent_credentials_never_reach_the_admin_surface`, `test_admin_token_is_not_an_agent_token`, `test_another_agent_cannot_use_the_approval` | — |
| T-15 | Insecure agent-to-agent delegation | **Mitigated** | A delegation chain can only remove permissions; `parent_action_id` grants nothing | `tests/unit/test_policies.py::test_delegation_chain_only_removes_permissions`, `test_delegation_chain_and_parent_grant_nothing` | Verified delegation, so that the chain itself is authenticated rather than claimed (beta) |

### 1.4 Insider and admin abuse

| ID | Threat | Status | Built in | Proved by | Open items |
|---|---|---|---|---|---|
| T-16 | Approver approves their own agent's action | **Mitigated** | `forbid_owner_approval`, always on for flagged approvals; one vote per person | `test_flagged_approval_needs_confirmation_and_no_owner`, `test_double_decisions_and_wrong_roles_are_refused`, `test_two_approvers_when_the_policy_asks` | Owner-approval ban for every MEDIUM approval as a tenant setting |
| T-17 | Admin silently weakens a policy, acts, then restores it | **Partial** | Policy versions with author and time in the audit log; rollback | `test_create_update_rollback_delete`, `test_policy_rbac` | Alert on policy change (an alert rule exists in Phase 16; a default rule is not shipped); four-eyes for policy changes |
| T-18 | Audit records edited or deleted | **Mitigated** | Append-only tables, hash chain, signed checkpoints, SIEM export (#94) | `test_audit_chain.py`: `test_tampering_is_detected`, `test_missing_proposal_entry_is_reported`; `test_siem_export_stops_before_unsealed_entries` (#94) | Rotating `REINLY_SECRET_KEY` breaks verification of old checkpoints (secrets audit F-2) |
| T-19 | Global kill switch misused | **Mitigated** | SuperAdmin only, reason and confirmation required, audited | `test_global_stop_needs_reason_confirmation_and_superadmin` | Alert to all admins on engage |

### 1.5 Platform attacks

| ID | Threat | Status | Built in | Proved by | Open items |
|---|---|---|---|---|---|
| T-20 | Governance made unavailable so agents run unchecked | **Mitigated** | Fail closed in SDK, API and gateway | `test_failure_injection.py` (all), `test_unreachable_gateway_fails_closed`, `test_execute_without_a_gateway_fails_closed_and_keeps_the_approval` | Chaos tests under load (18.12) |
| T-21 | Secrets leak through logs, audit or dashboard | **Mitigated** | Redaction by key and by pattern; `SecretStr` settings; vault; **retention removes action parameters and results after 90 days** (18.7); **TLS required on every link outside local** (18.6) | `test_secrets_hygiene.py`, `tests/unit/test_secret_settings.py`, `tests/unit/test_redaction.py`, `test_privacy.py`, `tests/unit/test_tls.py` | Secrets audit F-2, F-3, F-5 (`docs/security/secrets-audit.md`); gateway journal retention |
| T-22 | Sandbox escape from the terminal executor | **Partial** | Container sandbox, non-root, no network, limits | Gateway executor tests | Pen test 10.3.4 / 18.2 (human) |
| T-23 | Compromised dependency, adapter or MCP server | **Partial** | CI dependency and container scanning; **license audit in CI** (18.16); MCP tools governed as actions; the MCP proxy strips `REINLY_*` from the upstream's environment | `sdk-python/tests/frameworks/test_mcp_proxy.py::test_upstream_does_not_get_the_reinly_key` | Dependabot security alerts are disabled (repository setting); no lock file for the image (`dependency-audit.md` D-1, D-2); SBOM per release |
| T-24 | Dashboard attacks (XSS, CSRF, session theft) | **Partial** | React escaping, no `dangerouslySetInnerHTML`; tokens in memory only and bearer auth, so no CSRF surface | `dashboard/src/auth/session.test.ts`, `dashboard/src/test/flows.test.tsx` | Content-Security-Policy header in the reference deployment; OWASP review 14.5 (human) |
| T-25 | Cascading failures across agents | **Partial** | Per-client rate limits; **per-agent and per-tenant proposal quotas** (18.14), fail closed if Redis is down; suspension cascades to children | `test_suspension_cascades_and_shows_in_the_state`, `test_quotas.py` | Chaos tests (18.12) |
| T-26 | Rogue agent that behaves until it doesn't | **Partial** | Every action governed; anomaly detection; kill switch | `test_analytics.py`, `test_kill_switch.py` | — |

### 1.6 New threats (Phases 13–18)

| ID | Threat | Attacker | STRIDE | L / I | Status | Built in | Proved by | Open items |
|---|---|---|---|---|---|---|---|---|
| T-27 | SSO abuse: forged ID token, weak algorithm, login CSRF, replayed state, account takeover through an unverified e-mail, open redirect after login | AT-3 | S, E | M / H | **Mitigated** (#94) | `auth/oidc.py`: exact issuer, RS256/ES256/EdDSA only, nonce and azp checks, single-use state, PKCE S256, verified e-mail only, domain allowlist, JIT users get least privilege, `safe_next` | `test_sso.py` (15 tests), e.g. `test_forged_signature_and_weak_algorithms_are_refused`, `test_state_is_single_use_and_must_exist`, `test_next_paths_cannot_leave_the_dashboard`, `test_idp_outage_fails_closed` | Phase 17 auth security review (human) |
| T-28 | Forged or replayed Slack approval press; a Slack user who isn't an approver; a user from another workspace or tenant | AT-3, AT-4 | S, E | M / H | **Mitigated** (#94) | v0 HMAC signature, 300 s window, Slack user mapped by e-mail to an active approver in the same tenant, no Approve button for flagged approvals | `test_unsigned_or_stale_presses_are_refused`, `test_people_who_may_not_decide_are_refused`, `test_users_of_another_tenant_are_refused`, `test_flagged_approvals_have_no_approve_button` | A Slack account takeover equals an approver takeover: recommend SSO-enforced Slack |
| T-29 | SIEM export tampered with or sent somewhere else | AT-3 | T, I | L / M | **Mitigated** (#94) | Signed batches; https/TLS required in production; cursor moves only after success | `test_siem_http_export_is_signed_ordered_and_moves_on_only_after_success`, `test_siem_settings_are_checked` | — |
| T-30 | MCP upstream server reads the agent's Reinly credentials | AT-5 | I | M / H | **Mitigated** | `mcp_proxy.py` removes `REINLY_*` from the upstream environment | `sdk-python/tests/frameworks/test_mcp_proxy.py::test_upstream_does_not_get_the_reinly_key` | MCP SDK 2.x port |
| T-31 | Command written to dodge deny patterns (`/bin/rm`, newline, quotes, `sh -c`) | AT-1, AT-2 | T, E | H / H | **Mitigated** (this PR) | ADR-0008; `actions/shell.py` | `test_shell_evasion.py`, `test_destructive_variants_are_blocked_end_to_end` | Was: blocked → **pending HIGH approval**. Never auto-approved, but it relied on a human noticing |
| T-32 | Success returned before the database commit (a failed commit reported as success) | — (bug) | T, R | M / H | **Mitigated** (#92/#94) | `core/deps.py`: session commit runs before the response | `tests/unit/test_session_commit_order.py` | — |
| T-33 | Draining an agent's or tenant's budget to trigger auto-suspend (denial of service), or usage reports that hide cost | AT-2 | D, R | M / M | **Partial** | Budgets with alert and optional auto-suspend; usage needs an agent token; gateway-recorded usage is authoritative | `test_budget_alerts_once_and_auto_suspends`, `test_usage_needs_an_agent_token` | Agent-reported (advisory) usage is trusted for advisory agents; per-tenant quotas (18.14) |
| T-34 | An admin endpoint added later without the admin check | AT-2 | E | L / H | **Mitigated** | Every operation the API design marks admin-only is tested with agent credentials | `test_every_admin_operation_is_covered`, `test_agent_credentials_never_reach_the_admin_surface`, `test_unbuilt_operations_are_really_absent` | `/v1/admin/users` (user management API) is designed but not built; when it is built, the test forces it through the check |

## 2. OWASP Top 10 for Agentic Applications: coverage now

| Risk | Threats | Coverage at v1.0 |
|---|---|---|
| ASI01 Agent goal hijack | T-07, T-08 | Strong for impact (injection resilience suite); detection out of scope |
| ASI02 Tool misuse | T-01, T-04, T-05, T-12, T-31 | Strong |
| ASI03 Identity and privilege abuse | T-02, T-03, T-11, T-13, T-14, T-21, T-27 | Strong, except T-02 (open) |
| ASI04 Agentic supply chain | T-23, T-30 | Partial |
| ASI05 Unexpected code execution | T-05, T-06, T-22, T-31 | Strong; pen test pending |
| ASI06 Memory and context poisoning | T-07 | Out of scope; impact limited by action controls |
| ASI07 Insecure inter-agent communication | T-14, T-15 | Strong for claimed delegation; verified delegation in beta |
| ASI08 Cascading failures | T-20, T-25 | Partial until quotas (18.14) and chaos tests (18.12) |
| ASI09 Human–agent trust exploitation | T-08, T-09, T-10, T-28 | Strong for approvers; calibration pending |
| ASI10 Rogue agents | T-26 | Partial |

## 3. Out of scope

Unchanged from the draft: attacks on the LLM provider, detecting prompt injection in model inputs, and physical or host-level attacks on the Reinly server.

## 4. Open items, by owner

| Item | Threats | Task | Executor |
|---|---|---|---|
| External penetration test | T-01, T-06, T-22, T-24, T-27 | 18.2 | Human |
| Calibrate risk thresholds | T-09 | 7.2.8 | Human |
| Per-agent certificate binding | T-13 | follow-up to 18.6 | AI, needs an ADR |
| Chaos tests | T-20 | 18.12 | AI |
| Enable Dependabot alerts; lock file for the image; SBOM | T-23 | follow-up to 18.16 | Human (setting), AI |
| Signing-key ring and KEK rotation | T-18, T-21 | follow-up (secrets audit F-2, F-3) | AI, needs an ADR |
| SDK credential-env warning | T-02 | 19.7 | AI |
| SQL and HTTP normalisation like ADR-0008 | T-05 | follow-up | AI |
| Default alert rule for policy changes | T-17 | follow-up | AI |
| CSP header where the dashboard is served (the Helm chart doesn't serve it) | T-24 | follow-up | AI |
