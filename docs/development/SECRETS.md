# 1.2.6 — Secrets Management for Development

Status: PROPOSED.

## Rules

1. **No secrets in git, ever** — not in code, config, tests, docs, issues or PR descriptions. The repository is **public**.
2. Every secret has an owner and a place it lives (below). If you don't know where a secret should go, ask before creating it.
3. If a secret is committed by mistake: **rotate it immediately** (deleting the commit is not enough — it is already public), then tell the team.

## Where secrets live

| Secret type | Where | Who can access |
|---|---|---|
| Local development values (local DB password, local signing key) | `.env` in your clone, created from `.env.example`. Git-ignored. Use throwaway values. | You |
| Shared development/staging secrets (staging DB, third-party API keys, cloud credentials) | Shared vault in the team password manager (proposed: Bitwarden or 1Password team vault — decide at kickoff) | Team members |
| CI secrets | GitHub → Settings → Secrets and variables → Actions (repository or environment secrets) | Repo admins; exposed only to workflows |
| Staging/production runtime secrets | Platform secret store of the deployment environment, chosen in 3.2.3 (e.g. Kubernetes secrets with sealed-secrets/external-secrets, or the cloud provider's secret manager) | Deployment pipeline |
| Credentials held by the Reinly execution gateway (in the product) | Reinly's own credential vault (10.3.1), encrypted at rest | Gateway only |

## Guardrails

- `.gitignore` excludes `.env`, `.env.*` (except `.env.example`), `*.pem`, `*.key`.
- **gitleaks** runs in the pre-commit hook and in CI on every PR (`.gitleaks.toml`).
- `detect-private-key` pre-commit hook.
- Application logging redacts secrets (3.1.9) and the audit log redacts action parameters (5.2.6).
- CI workflows use `permissions: contents: read` by default; secrets are never echoed and are not available to PRs from forks.

## Adding a new secret

1. Add the variable name with a safe placeholder to `.env.example` and a comment explaining it.
2. Put the real value in the right place from the table above.
3. Read it in code through the settings object (`REINLY_` prefix), never from a hard-coded default.
4. Mention it in the PR description (name only, never the value).

## Rotation

- Shared dev/staging secrets: rotate when someone leaves the team, after any suspected leak, and at least every 6 months.
- Signing keys support a key ID so we can rotate without downtime (designed in 2.1.5/10.1.2).
