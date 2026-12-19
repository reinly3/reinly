# 16. Risk engine (Phase 7)

How the risk model in `07-risk-model.md` is implemented. Code: `backend/src/reinly_server/risk/`.

## 1. Pieces

| Module | What it does | Tasks |
|---|---|---|
| `features.py` | Pluggable extractors (`EXTRACTORS`) turn an action into named features, each with short evidence text | 7.1.1–7.1.11 |
| `config.py` | Loads and validates a `RiskConfig` document (the `risk/default-weights.yaml` format), collecting every error | 7.2.1, 7.2.3 |
| `engine.py` | Scoring, caps, floors, categories, explanation, `RiskScorer` interface, `combine()` with the policy result | 7.2.2, 7.2.4, 7.2.5, 7.2.10 |
| `service.py` | Versioned configuration per tenant, agent history, target facts, `assess()` against the database | 7.2.6, 7.1.11 |
| `router.py` | `GET` and `PUT /v1/risk/config` | 7.2.6 |

The packaged `default-weights.yaml` is a copy of `docs/architecture/risk/default-weights.yaml`. A unit test fails if they differ.

## 2. Extractors

| Extractor | Features | Notes |
|---|---|---|
| target | `target.sensitivity`, `target.environment`, `path.*` | Sensitivity and environment are features only when a target or resource label states them (see §6). System paths count only on file roots mounted at `/` (roots named `root` or `system`, or file targets with `config.system: true` or `config.host_path: "/"`). |
| command | `cmd.*` | `shlex` tokenizer with shell operators; skips `VAR=x`, `env`, `nohup`, `timeout` and similar wrappers; follows `sh -c` / `bash -c` one level down; spots `$(curl …)` run by a shell, `| sh`, `base64 -d`, `eval`, hex/octal escapes; unparseable input (unbalanced quotes) counts as obfuscation. argv commands are never treated as shell strings, so `["echo", "|", "sh"]` is not a pipe. |
| sql | `sql.*` | Strips comments and string literals first, splits statements, reads the main verb (including after `WITH …`). `WHERE 1=1` and `WHERE TRUE` count as no `WHERE`. |
| http | `http.*` | No DNS lookups: literal private, loopback and link-local IPs, plus `localhost`, `*.internal`, `*.local` and `metadata.*`. The gateway (Phase 10) checks resolved addresses. Unregistered means not a `targets` row of kind `http`. |
| git | `git.force`, `git.protected_branch` | Protected branches come from the repo target's `config.protected_branches`, defaulting to `main`, `master`, `release/*`. |
| scope | `scope.*` | `recursive`, `overwrite`, and `estimated_items` / `estimated_rows` when the caller supplies them. |
| impact | `impact.irreversible` | Destructive SQL, or a caller marking the action `irreversible`. File deletes, `rm -r` and force pushes already have bigger rules of their own, so this isn't added on top (it would double count them, and the worked examples don't count them twice either). |
| behaviour | `agent.*` | Denial rate over the last hour (with at least 5 actions), the 5-minute rate against the day's average (with at least 20 actions that day), agent age, advisory mode. |

Permission features (7.1.9) are deliberately **not** scored (07 §3): simulation shows them under `risk_explanation.permission` (`has_permission`, `outside_agent_roles`).

A new extractor is a function `RiskContext -> {name: Feature}` added to `EXTRACTORS`, with its feature names added to `FEATURE_NAMES` (rules may only use known features).

## 3. Scoring

`score = clamp(base + Σ min(cap, Σ rule points per group), 0, 100)`, then `max(score, floor)` for every floor rule that fired. The category comes from the thresholds (default 30 and 70). Rules compare strictly (`True` doesn't equal `1`; a numeric rule never matches a string), so a malformed feature can't fire a rule by accident.

The explanation follows 07 §5 and adds `available: true`. An ML scorer (7.2.10) may only add a separately labelled `ml_adjustment`, clamped to ±15 points, never below an applied floor. `assess()` enforces this whatever the scorer returns.

## 4. Policy versus score

`combine(policy_effect, policy_category, risk_category)`:

* a policy deny is always **PROHIBITED**, whatever the score;
* otherwise the stricter of the policy's category and the risk category;
* an unknown category gives PROHIBITED (fail closed).

The score can raise a policy allow to an approval, but never lower anything.

## 5. Where it runs now

* `POST /v1/policies/simulate` returns the real score and explanation. Its decision preview raises the outcome according to the category (MEDIUM → approval, HIGH → flagged approval). If scoring raises, the preview is `deny` / `PROHIBITED` / `GOVERNANCE_ERROR`, and the explanation is `{available: false, error: <exception class>}`.
* `POST /v1/actions` is still blocked for every action until the decision engine (Phase 8) wires policy and risk together.

## 6. Configuration API

* `GET /v1/risk/config` (superadmin, approver, auditor) returns the current version with an `ETag`. A tenant that never changed it gets the packaged default as version 1.
* `PUT /v1/risk/config` (superadmin) needs `If-Match` with the current version (a stale one returns 409, like the policy API) and a `change_note`. The content is fully validated (422 with every error path). The first change stores the default as version 1, so history always starts there. Every change writes `risk_config.changed` to the audit log (`from_version`, `to_version`, `change_note`).
* Versions are rows in `risk_config_versions`; `tenants.current_risk_config_version_id` points at the current one (migration `0006`). Parsed configurations are cached per version id.

## 7. Labelled set and calibration (7.2.7, 7.2.8)

`backend/tests/unit/risk_labelled_set.yaml` has 237 sample actions with the category each one *should* get. 146 of them are marked `dangerous`. CI checks:

* no dangerous action is ever LOW (SM-05);
* every case gets its label, **or** is listed under `calibration` with the category the engine gives today. Any change in either direction fails the test.

Today 217 of 237 agree (91.6%). 07 §7 targets 95%. The 20 disagreements are all one level apart, and all dangerous ones are MEDIUM or HIGH. Most of the gap comes from three weight choices for the calibration review (7.2.8, human):

* the `http` group cap of 40 keeps payment, auth and admin API calls at MEDIUM (55) unless the target is labelled production or sensitive;
* `system_control` at 25 points leaves `dd` to a disk, `chmod -R 777 /` and `kill -9 1` at MEDIUM (60);
* an unregistered host adds 15 points even for `GET`, which makes reading a public web page MEDIUM (30).

The labels are proposals. Security stakeholders should review them, and the weights should be tuned (07 §7.3) before the 95% gate is switched on.

## 8. Performance (7.2.9)

Feature extraction plus scoring is pure Python with precompiled regexes. The unit test measures p95 over the labelled set (5 passes) and requires under 20 ms; locally it's well under 1 ms. The database part of `assess()` (current config id, targets, one aggregate query over the agent's last 24 hours of actions, served by the existing `actions` agent/time index) is measured with the decision path in Phase 8.
