# Compliance control mapping: SOC 2 and ISO/IEC 27001:2022 (task 18.15)

- **Status:** v1.0, 2026-12-22. This is a mapping, not an attestation. Reinly has **no SOC 2 report and no ISO 27001 certificate**. Both are issued by an auditor for an organisation, not for a product.
- **Purpose:** this page shows two things:
  1. how Reinly helps a customer meet controls when AI agents act in their systems (§1 and §2);
  2. which practices of the Reinly project itself support a later audit (§3).
- **Evidence:** each control points to the code, test or document that proves it. An auditor will want the customer's own configuration and records as well, such as the audit log export, the policy versions and the approval records.

## 1. SOC 2 Trust Services Criteria (2017, revised points of focus 2022)

| Criterion | What it asks | How Reinly supports it | Evidence |
|---|---|---|---|
| CC3.2, CC3.4 | Identify and assess risks, including changes | Every action gets a risk score and category before it runs; risk configuration is versioned and its changes are audited | `docs/architecture/16-risk-engine.md`; `test_risk.py`; `GET /v1/analytics/risk-tuning` |
| CC5.2, CC5.3 | Control activities over technology, set out in policies | Agent permissions and approval rules are written as versioned, reviewable policy documents, enforced before execution with deny by default | `docs/architecture/15-policies-and-roles.md`, ADR-0007; `test_policies.py` |
| CC6.1 | Logical access security over protected information | Agents never hold resource credentials; the gateway executes with credentials sealed in an encrypted vault | ADR-0005; `reinly_gateway/vault.py`; `test_gateway.py` |
| CC6.2, CC6.3 | Register, authorise and remove users; role-based access | Agent registry with roles; dashboard roles (SuperAdmin, Approver, Auditor); key revocation takes effect immediately; SSO with group-to-role mapping | `docs/architecture/12-authentication.md`, `13-sso-oidc.md`; `test_agent_registry.py`, `test_sso.py` |
| CC6.6 | Protect against threats from outside the system boundary | Every agent action passes the governance boundary; agent credentials can't reach the admin API | `test_prompt_injection.py`, `test_tenant_isolation.py` |
| CC6.7 | Protect information in transmission | TLS is required on every link outside local; optional mutual TLS for agents and API → gateway | `docs/operations/tls.md`; `tests/unit/test_tls.py` |
| CC6.8 | Prevent unauthorised or malicious software | Shell commands are parsed, and obfuscation and download-to-shell are scored high or denied; sandboxed terminal executor | `test_shell_evasion.py`; `docs/architecture/19-execution-gateway.md` |
| CC7.1 | Detect configuration changes and vulnerabilities | Policy and risk-config changes are versioned and audited; dependency, container and secret scans in CI | `.github/workflows/ci.yml`; `docs/security/dependency-audit.md` |
| CC7.2 | Monitor for anomalies | Anomaly detection, alert rules, a live activity feed, Prometheus metrics and alerts | `docs/architecture/23-analytics.md`; `infra/observability/` |
| CC7.3, CC7.4 | Evaluate events; respond to incidents | Per-agent suspension and global kill switch (< 2 s); runbook; audit export to a SIEM | `docs/architecture/20-kill-switch.md`; `docs/operations/runbook.md`; `24-integrations.md` |
| CC8.1 | Authorise, test and approve changes | For agent actions: human approval bound to the exact payload hash, separation of duties (no self-approval for flagged actions) | ADR-0006; `test_approvals.py` |
| A1.2, A1.3 | Backup, recovery and testing of recovery | Backup and restore scripts; a drill in CI that verifies every row count and every audit chain on the restored copy | `scripts/backup_restore_drill.py`; `docs/testing/phase-18-performance-resilience.md` |
| C1.1, C1.2 | Protect and dispose of confidential information | Redaction in logs and audit; action parameters purged after the retention period | `docs/security/secrets-audit.md`; `docs/operations/privacy.md` |
| P4.2, P4.3 (privacy) | Retain and dispose of personal information | Retention settings; erasure and export of a user's data | `docs/operations/privacy.md`; `test_privacy.py` |
| CC2.1, CC4.1 | Generate quality information; monitoring activities | Append-only, hash-chained audit log with signed checkpoints and verification | `docs/architecture/10-audit-integrity.md`; `test_audit_chain.py` |

## 2. ISO/IEC 27001:2022 Annex A

| Control | Title | How Reinly supports it | Evidence |
|---|---|---|---|
| 5.15 | Access control | Deny-by-default policies for agents; role-based dashboard access | `15-policies-and-roles.md` |
| 5.16, 5.18 | Identity management; access rights | Agent identities with keys, rotation, revocation and teams; user roles; SSO | `12-authentication.md`, `13-sso-oidc.md` |
| 5.24–5.26 | Incident management planning, assessment and response | Kill switch, suspension, runbook, alerting | `20-kill-switch.md`, `runbook.md` |
| 5.28 | Collection of evidence | Tamper-evident audit log; export with chain hashes | `10-audit-integrity.md` |
| 5.34 | Privacy and protection of PII | Retention, erasure, export; redaction | `docs/operations/privacy.md` |
| 8.2 | Privileged access rights | Destructive and privileged actions need flagged approval or are denied; the global stop is SuperAdmin only | Default policy pack; `test_kill_switch.py` |
| 8.3 | Information access restriction | Per-resource permissions (file roots, database connections, HTTP hosts, git branches); tenant isolation | `test_tenant_isolation.py` |
| 8.5 | Secure authentication | Short-lived tokens, argon2id, lockout, refresh rotation with reuse detection, optional mTLS | `12-authentication.md`; `tls.md` |
| 8.8 | Management of technical vulnerabilities | CI scanning; dependency audit | `dependency-audit.md` |
| 8.9 | Configuration management | Versioned policies and risk configuration; settings validated at start-up (unsafe production configuration refused) | `core/config.py`; `test_config.py` |
| 8.10 | Information deletion | Parameter retention purge; user erasure | `privacy.md` |
| 8.12 | Data leakage prevention | Redaction; credentials never returned by any API; secrets-hygiene test | `secrets-audit.md` |
| 8.13 | Information backup | Backup scripts and verified restore drill | `backup_restore_drill.py` |
| 8.15 | Logging | Every proposed and executed action logged before evaluation; append-only | `14-actions-and-audit-log.md` |
| 8.16 | Monitoring activities | Metrics, dashboards, alert rules, anomaly detection | `infra/observability/`, `23-analytics.md` |
| 8.20, 8.21 | Network security; security of network services | TLS everywhere; gateway as the only path to protected resources | `tls.md`; ADR-0005 |
| 8.24 | Use of cryptography | Ed25519 token and checkpoint signatures, AES-256-GCM vault, HKDF key derivation, TLS | `secrets-audit.md` §1 |
| 8.25, 8.28, 8.29 | Secure development life cycle, secure coding, security testing | See §3 | §3 |
| 8.32 | Change management | Human approval of agent changes bound to the payload; for Reinly itself, reviewed PRs | ADR-0006; §3 |

## 3. Practices of the Reinly project itself

| Practice | Where |
|---|---|
| Every change through a pull request with review; AI-written changes are drafts that need a human review, and decision-path changes need 2 approvals | `docs/development/BRANCHING_AND_REVIEWS.md`, `CLAUDE.md` |
| Fail-closed rule for decision-path code, with a test for each error path | `CLAUDE.md`; `test_failure_injection.py` |
| Threat model with mitigation tracking | `docs/security/threat-model.md` |
| CI: lint, strict typing, unit, integration and end-to-end tests, secret scan, container scan, dependency audit | `.github/workflows/ci.yml` |
| Secrets never committed; fake test values built at runtime | `docs/development/SECRETS.md`; `secrets-audit.md` |
| Definition of Done | `docs/development/DEFINITION_OF_DONE.md` |

## 4. Gaps an auditor would raise (as of this version)

| Gap | Control | Plan |
|---|---|---|
| No external penetration test yet | ISO 8.29; SOC 2 CC4.1 | 18.2 (human) |
| No signing-key rotation without downtime; no KEK rotation | ISO 8.24 | Secrets audit F-2, F-3 |
| Organisational controls (HR security, supplier management, risk register ownership, management review) are not product features | ISO clauses 4–10, Annex A 5.x and 6.x; SOC 2 CC1 | The customer's or operator's ISMS |
| SSO and Slack are per deployment, not per tenant | ISO 5.15 (multi-organisation hosting) | `25-multi-tenancy.md` §4 |
| 24-hour soak and failover not yet tested on production-like infrastructure | SOC 2 A1.2 | `phase-18-performance-resilience.md` §6 |
