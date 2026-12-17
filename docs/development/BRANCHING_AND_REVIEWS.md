# 1.2.2 — Branching Strategy and PR Review Rules

Status: PROPOSED — agree at kickoff (1.2.10).

## Branching model: trunk-based with short-lived branches

- `main` is the only long-lived branch. It must always build and pass CI.
- All work happens on short-lived branches cut from `main` and merged back through a pull request, ideally within 1–3 days.
- No `develop` branch, no release branches until v1.0. Releases are tags on `main` (`v0.1.0`, …). Hotfix branches from a tag are introduced only if we need to patch an old release.

### Branch names

`<type>/<task-id>-<short-description>`, all lowercase with hyphens.

| Type | Use for | Example |
|---|---|---|
| `feat` | New functionality | `feat/4.1.2-register-agent-endpoint` |
| `fix` | Bug fix | `fix/9.3-approval-hash-ordering` |
| `docs` | Documentation only | `docs/2.2.4-policy-format` |
| `chore` | Tooling, CI, dependencies, repo setup | `chore/1.2.4-ci-pipeline` |
| `refactor` | Code change with no behaviour change | `refactor/6.3.1-policy-matcher` |
| `test` | Tests only | `test/10.3.3-bypass-suite` |
| `spike` | Throw-away experiments (never merged) | `spike/sandbox-gvisor` |

Branches created by AI agents use the same scheme with an `ai/` prefix, e.g. `ai/feat/4.1.2-register-agent-endpoint`, so the team can see at a glance which PRs need AI-code review attention.

### Commit messages

[Conventional Commits](https://www.conventionalcommits.org/): `type(scope): summary`, imperative mood, ≤ 72 characters, schedule task ID in the body or footer.

```
feat(auth): add agent registration endpoint

Implements POST /v1/agents with hashed API keys.

Task: 4.1.2
```

Scopes: `backend`, `sdk`, `dashboard`, `infra`, `docs`, `ci`, or a component (`auth`, `log`, `policy`, `risk`, `decision`, `approval`, `gateway`, `kill`, `cost`).

## Pull request rules

1. **Every change to `main` goes through a PR.** No direct pushes, including admins (except a documented emergency, recorded in the PR afterwards).
2. **One task per PR** where possible. Title: `[<task id>] <summary>`, e.g. `[4.1.2] Agent registration endpoint`. Keep PRs under ~400 changed lines of code (generated files and lockfiles excluded); split larger work.
3. **Fill in the PR template**: what and why, task ID, how it was tested, risks, and screenshots for UI changes.
4. **CI must be green** before review is requested.
5. **Reviews required:**
   - At least **1 approving review** from a team member who did not write the code.
   - **2 approvals** for changes to the decision path — `auth`, `policy`, `risk`, `decision`, `approval`, `gateway`, `kill` — and for CI, security or secrets configuration. These are the areas where a bug means governance fails open.
   - **AI-authored PRs** always need at least one human approval; the human reviewer reads the full diff, not just the summary. AI agents never approve or merge PRs.
6. **Merge method: squash merge.** The squash commit message follows Conventional Commits and keeps the task ID.
7. **Delete the branch** after merging.
8. **Update `docs/development/tasks.yaml`** (task status, PR number) in the same PR.
9. Draft PRs are welcome for early feedback; reviewers don't need to review drafts unless asked.

### Review checklist (for reviewers)

- Does it do what the task says, and only that?
- Are there tests for the new behaviour and for the failure paths?
- **Fail closed?** On any error in the decision path, is the action denied?
- Any secrets, tokens or personal data logged or stored unredacted?
- Are tests unchanged in a way that weakens them (assertions removed, tests skipped, expected values edited to match new output)? If so, is there a clear reason?
- Is the public API / OpenAPI spec / SDK interface change intentional and documented?

### Review response time

- First review within **1 working day** of the review request.
- Blocking feedback is marked as such ("blocking:" prefix); everything else is a suggestion.

## Branch protection settings for `main` (to be applied by a repo admin)

The repository is currently **public**, so branch protection is available on GitHub's free plan. Recommended settings (Settings → Branches → Add rule, or a ruleset):

- Require a pull request before merging
  - Required approvals: **1** (raise to 2 for decision-path paths via CODEOWNERS once the team's GitHub usernames are known)
  - Dismiss stale approvals when new commits are pushed
  - Require approval of the most recent push
  - Require conversation resolution before merging
- Require status checks to pass: `backend (py3.11)`, `backend (py3.12)`, `backend (py3.13)`, `sdk-python (py3.11)`, `sdk-python (py3.12)`, `sdk-python (py3.13)`, `Repo checks`, `Secret scan (gitleaks)`
  - Require branches to be up to date before merging
- Require linear history (squash merges only)
- Block force pushes and branch deletion
- Do not allow bypassing the above settings (applies to admins too)

Also: Settings → General → Pull Requests → allow **squash merging only**, and enable "Automatically delete head branches".

## Tags and versions

- Semantic Versioning. Pre-1.0: `0.MINOR.PATCH`; breaking changes allowed in minor versions until v1.0.
- Milestones are tagged: `m0`, `m1`, … for internal reference; product releases as `vX.Y.Z` (MVP will be `v0.1.0`).
