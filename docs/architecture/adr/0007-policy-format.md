# ADR-0007: Policy format: own YAML documents, deny-overrides, default deny

- **Status:** Proposed. Depends on OQ-01 (positioning against Microsoft AGT).
- **Date:** 2026-12-17
- **Deciders:** to be confirmed at M1 design review
- **Schedule task / related:** 2.2.4, 6.2.x, 6.3.x, 20.5, OQ-01, US-POL-*, NFR-02

## Context

Admins and security officers write policies (P-1, P-2). Policies must be reviewable in a PR, testable before saving, fast to evaluate (< 10 ms), and safe by default. They also need an approval concept (`require_approval` with options) that general-purpose policy languages don't have.

## Decision

- Policies and roles are **YAML (or JSON) documents** with `apiVersion: reinly.dev/v1`, `kind: Policy | Role`, validated by `policy.schema.json`.
- **Three effects:** `allow`, `deny`, `require_approval`. **Deny overrides**, then approval, then allow. With no permission at all, the default is **deny**.
- Matching uses **unified resource strings** with globs, plus RE2 regexes for commands and SQL, statement kinds, HTTP methods, exact parameter values and resource labels. Policies never depend on the risk score.
- `enforcement: dry_run` lets new policies be observed before they are enforced.
- The format is designed to be **exportable to Cedar** later, and we avoid features Cedar can't express.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **Own YAML format (chosen)** | Fits our concepts exactly (approvals, resource strings, dry run); easy for non-programmers; small, fast evaluator | We maintain an evaluator and linter; not a standard |
| OPA / Rego | Standard, very expressive | Rego is hard for admins to write and review; evaluation latency and sidecar ops; no approval concept |
| Cedar | Fast, analysable, readable | No approval effect; Python bindings less mature; would still need wrappers for our concepts |
| Accept Microsoft AGT YAML | Ecosystem compatibility | Ties our core model to a competitor's evolving format; unclear approval semantics |
| Policies as Python code | Unlimited flexibility | Unreviewable by security officers; unsafe to run admin-supplied code |

## Consequences

- Phase 6 builds: schema validation, compiler (globs/RE2), evaluator, linter, simulator, versioning.
- RE2 requires the `google-re2` package (C++ extension, wheels for common platforms). If packaging becomes a problem, fall back to Python `re` with input-length limits and a per-pattern timeout via a worker thread.
- If OQ-01 is decided as "build on AGT/Cedar", this ADR is superseded. The resource-string and verb model stay useful either way.
