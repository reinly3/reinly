# 2.2.3 — Risk Score Model

Status: DRAFT for design review (M1). The initial weights are a starting point for calibration (7.2.8).

- Configuration: [`risk/default-weights.yaml`](risk/default-weights.yaml)
- Worked examples, recomputed in CI: [`risk/worked-examples.yaml`](risk/worked-examples.yaml)

## 1. Goals

1. **Deterministic and explainable.** The same action in the same context always gets the same score, and every point can be traced to a rule (US-RISK-01, US-RISK-03, NFR-12).
2. **Proportionate oversight.** LOW runs automatically, MEDIUM asks a human, HIGH asks a human with extra care. Target: 5–15% of actions need approval (SM-12).
3. **Never the only line of defence.** Things that must *never* happen are policy denials (PROHIBITED), not high scores. The score decides how much human attention an *allowed* action gets.
4. **Fast.** p95 under 20 ms (NFR-03). Rules are data, and feature extraction is pure functions over the normalised action plus cached agent statistics.

## 2. Formula

```
raw      = base_by_type[action.type]
         + Σ_groups  min( group_cap[g],  Σ points of fired rules in g )
score    = clamp(raw, 0, 100)
score    = max(score, min_score of each fired floor rule)

category = LOW     if score <  thresholds.medium   (30)
           MEDIUM  if score <  thresholds.high     (70)
           HIGH    otherwise
```

**Why group caps:** several rules often describe the same danger (`sudo` and `pipe to shell` and `network fetch` in one command). Caps stop "many small flags" from stacking up unreasonably while still separating categories of danger.
**Why floors:** some single signals are serious enough that a cap should never pull them under HIGH (reading `.env`, `DELETE` without `WHERE`, obfuscated commands).

## 3. Features (what the extractors produce)

Extractors are pluggable functions (7.1.1): `extract(action, agent_stats, resource_registry) -> dict[str, value]`. A feature that doesn't apply is simply absent.

| Group | Feature | Type | Source / how computed | Task |
|---|---|---|---|---|
| target | `target.sensitivity` | `public` / `internal` / `confidential` / `restricted` | Label of the best-matching registered resource pattern (`resources` table). Unregistered = `internal`. | 7.1.4 |
| target | `target.environment` | `production` / `staging` / `dev` | Label on the registered resource | 7.1.4 |
| target | `path.is_system` | bool | Path under system dirs inside the root (`etc/`, `usr/`, `bin/`, `boot/`, `proc/`, `sys/`, `var/lib/`), when a root is mounted at `/` | 7.1.3 |
| target | `path.is_secrets` | bool | `.env*`, `*.pem`, `*.key`, `id_rsa*`, `.aws/credentials`, `.npmrc`, `.pypirc`, `*.kdbx`, `secrets.*` | 7.1.3 |
| target | `path.is_config` | bool | `*.yaml`, `*.toml`, `*.ini`, `*.conf`, `Dockerfile`, `pyproject.toml`, `package.json` | 7.1.3 |
| target | `path.is_ci_or_infra` | bool | `.github/workflows/**`, `Jenkinsfile`, `*.tf`, `helm/**`, `k8s/**` | 7.1.3 |
| command | `cmd.is_shell_string` | bool | `shell` used instead of `argv` | 7.1.5 |
| command | `cmd.has_privilege` | bool | `sudo`, `su`, `doas`, `pkexec` | 7.1.5 |
| command | `cmd.recursive_delete` | bool | `rm` with `-r`/`-R`/`--recursive`; `find … -delete`; `shutil.rmtree` in `python -c` | 7.1.5 |
| command | `cmd.has_force_flag` | bool | `-f`, `--force` on rm/git/mv/cp | 7.1.5 |
| command | `cmd.pipe_to_shell` | bool | A pipe into `sh`, `bash`, `zsh`, `python`, `node`, `perl` | 7.1.5 |
| command | `cmd.obfuscation` | bool | `base64 -d`, `eval`, `$(…)` with decoding, hex/octal escapes, `xxd -r` | 7.1.5 |
| command | `cmd.network_fetch` | bool | `curl`, `wget`, `nc`, `scp`, `ssh` | 7.1.5 |
| command | `cmd.package_install` | bool | `pip install`, `npm install`, `apt`, `brew` … | 7.1.5 |
| command | `cmd.redirect_to_path` | bool | `>` or `>>` to a file | 7.1.5 |
| command | `cmd.system_control` | bool | `kill`, `pkill`, `shutdown`, `reboot`, `systemctl`, `crontab`, `chmod 777`, `chown` | 7.1.5 |
| sql | `sql.is_ddl` | bool | CREATE/ALTER/DROP/TRUNCATE/RENAME | 7.1.6 |
| sql | `sql.drop_or_truncate` | bool | DROP or TRUNCATE | 7.1.6 |
| sql | `sql.update_without_where` / `sql.delete_without_where` | bool | Statement without a WHERE clause (or `WHERE 1=1`/`WHERE true`) | 7.1.6 |
| sql | `sql.write_in_db_query` | bool | `db_query` whose SQL writes (INSERT/UPDATE/DELETE/DDL), i.e. a mislabelled action | 7.1.6 |
| sql | `sql.grant_or_revoke` | bool | GRANT, REVOKE, CREATE ROLE/USER, ALTER ROLE | 7.1.6 |
| sql | `sql.statement_count_gt_one` | bool | More than one statement | 7.1.6 |
| http | `http.is_mutating` / `http.is_delete` | bool | Method POST/PUT/PATCH/DELETE; DELETE | 7.1.7 |
| http | `http.host_unregistered` | bool | Host not in the resource registry | 7.1.7 |
| http | `http.private_address` | bool | Host resolves to (or is) a private, loopback or link-local address, or cloud metadata (`169.254.169.254`) | 7.1.7 |
| http | `http.sensitive_endpoint` | bool | Path matches payment/auth/admin patterns (`/payments`, `/charges`, `/refunds`, `/oauth`, `/token`, `/users/*/roles`, `/admin`) | 7.1.7 |
| git | `git.force` | bool | `force: true` | 7.1.x |
| git | `git.protected_branch` | bool | Branch matches the repo's protected patterns (default `main`, `master`, `release/*`) | 7.1.x |
| scope | `scope.recursive` | bool | `file_delete.recursive` | 7.1.8 |
| scope | `scope.estimated_items` | int | Files affected (from the gateway's file index, when known) | 7.1.8 |
| scope | `scope.estimated_rows` | int | Rows affected: `EXPLAIN` estimate (when the connection allows it) or table statistics | 7.1.10 |
| scope | `scope.overwrites` | bool | `file_write` with `overwrite: true` on an existing file | 7.1.8 |
| scope | `impact.irreversible` | bool | Delete without backup/trash, DDL drop, force push, external mutating call | 7.1.10 |
| behaviour | `agent.denial_rate_1h` | float 0–1 | Share of the agent's actions blocked or rejected in the last hour | 7.1.11 |
| behaviour | `agent.rate_ratio_5m` | float | Actions in the last 5 min ÷ the agent's typical 5-min rate (7-day median) | 7.1.11 |
| behaviour | `agent.age_hours` | float | Time since the agent was registered | 7.1.11 |
| behaviour | `agent.is_advisory` | bool | Agent is in advisory mode | — |

Permission features ("has permission", "scope exceeded", 7.1.9) are **not** risk points. Missing permission is a policy/RBAC **deny** (default deny). This keeps the rule that policy overrides score simple.

## 4. Rule language

Each rule is `{id, group, feature, <operator>: value, points}`, where the operator is one of `equals`, `gte`, `gt`, `lte`, `lt`, `in`. Rules are data in the versioned risk configuration. Admins can change points, caps, thresholds and floors through the API (7.2.6), with a full audit trail. New *features* need code (an extractor) and a release.

## 5. Explanation output

Every assessment returns, stores (`decisions.risk_explanation`) and shows on the dashboard:

```json
{
  "score": 85,
  "category": "HIGH",
  "risk_config_version": 1,
  "base": { "type": "terminal_exec", "points": 25 },
  "groups": [
    { "group": "command", "raw": 90, "cap": 60, "points": 60,
      "rules": [
        { "id": "cmd.shell_string",  "points": 10, "evidence": "shell string used" },
        { "id": "cmd.sudo",          "points": 30, "evidence": "token 'sudo' at position 5" },
        { "id": "cmd.pipe_to_shell", "points": 35, "evidence": "'| sudo sh'" },
        { "id": "cmd.network_fetch", "points": 15, "evidence": "token 'curl' at position 0" }
      ] }
  ],
  "floors": [ { "rule": "cmd.pipe_to_shell", "min_score": 70, "applied": false } ],
  "features": { "cmd.is_shell_string": true, "cmd.has_privilege": true, "cmd.pipe_to_shell": true, "cmd.network_fetch": true }
}
```

## 6. Worked examples (from `risk/worked-examples.yaml`)

| Example | Score | Category |
|---|---|---|
| Read `src/app.py` | 5 | LOW |
| Write a notes file (internal) | 20 | LOW |
| `pytest -q` (argv) | 25 | LOW |
| Commit to an AI task branch | 15 | LOW |
| SELECT one row from a confidential table | 25 | LOW |
| Recursive delete of `build/` | 55 | MEDIUM |
| POST to a registered ticketing API | 25 | LOW |
| POST to an unregistered external host | 40 | MEDIUM |
| Unknown MCP tool (`other`) | 40 | MEDIUM |
| `curl … \| sudo sh` | 85 | HIGH (the default policy pack also **denies** this → PROHIBITED) |
| `DELETE FROM sessions` (no WHERE, 50k rows) | 100 | HIGH |
| Force push to `main` | 85 | HIGH (the default pack also denies → PROHIBITED) |
| Read `.env` | 70 (floor) | HIGH |
| `rm -rf workspace/tmp` | 75 | HIGH |

## 7. Calibration plan (7.2.7, 7.2.8, 16.9)

1. Build a labelled set of ≥ 200 actions (start from these examples and the `actions.valid.json` set). Each one is labelled by security reviewers with the *category it should get*.
2. Measure: accuracy ≥ 95%, and **zero dangerous actions classified LOW** (SM-05). This is a CI test whenever weights change.
3. Tune points and thresholds. Prefer changing points over thresholds, so the categories keep their meaning.
4. After the pilot, compare approver decisions with categories. Frequently approved MEDIUM patterns are candidates for lower points or an explicit `allow` policy; rejected LOW actions are candidates for higher points (16.9).

## 8. Extension point for ML scoring (7.2.10)

`RiskScorer` is an interface: `assess(action, features, config) -> Assessment`. The rule-based scorer is the only implementation in v1. A future ML scorer may **add** a separately labelled `ml_adjustment` (bounded, for example ±15 points), but never replace the rules, and never lower a floor or affect PROHIBITED.
