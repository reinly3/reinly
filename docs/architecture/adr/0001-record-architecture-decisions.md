# ADR-0001: Record architecture decisions

- **Status:** Proposed
- **Date:** 2026-12-17
- **Deciders:** to be confirmed at kickoff (Anish, Riddhi, Zaid)
- **Schedule task / related:** 1.2.8

## Context

Reinly is built by a small team with help from AI coding agents, across 28+ weeks. Design choices made early (no-bypass gateway, approval binding, policy format, tech stack) constrain everything after. Without a written record, the reasons get lost, AI agents re-invent or contradict past decisions, and reviewers can't tell whether a change is intentional.

## Decision

We will record significant decisions as Architecture Decision Records (ADRs) in `docs/architecture/adr/`, one Markdown file per decision, numbered sequentially (`NNNN-short-title.md`), using `0000-template.md`.

A decision is "significant" if it is hard to reverse, affects more than one component, affects security or the public API/SDK, or was debated.

ADRs are immutable once accepted: to change a decision, write a new ADR that supersedes the old one and update the old one's status line only.

ADRs are proposed in a PR and become Accepted when the PR is merged with team approval.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| ADRs in the repo (chosen) | Versioned with code; reviewed in PRs; readable by AI agents | Requires discipline |
| Wiki / Notion pages | Easy to edit | Drifts from code; not reviewed; harder for agents to find |
| No formal record | No overhead | Decisions lost; repeated debates |

## Consequences

- Phase 2 produces several ADRs (deployment topology 2.1.2, no-bypass design 2.1.5, approval binding 2.1.6, policy format 2.2.4).
- `CLAUDE.md` instructs AI agents to read relevant ADRs before changing a component and to propose a new ADR rather than silently changing a decision.
