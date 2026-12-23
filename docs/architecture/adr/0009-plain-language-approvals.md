# ADR-0009: Approvals are described in plain words, derived from the payload

- **Status:** Proposed (needs the team's approval; it changes key layout decision 3 in `docs/design/WIREFRAMES.md`)
- **Date:** 2026-12-23
- **Deciders:** to be confirmed (Anish, Riddhi, Zaid)
- **Schedule task / related:** 13.5.5, ADR-0006, US-APR-02, T-08, T-09, T-10

## Context

The approval page showed the raw JSON payload first. Admins who don't read JSON couldn't tell what an agent wanted, so they had to guess or trust the agent's own explanation. Both defeat the purpose of asking a person.

ADR-0006 §2 says the UI shows the stored canonical payload and its hash, and never an agent-provided summary in place of it. That rule stays.

## Decision

The approval page leads with a description that **Reinly derives from the stored canonical payload**, the object the hash covers. It never uses the agent's words.

1. **Order:** what the agent wants, the facts, whether it can be undone, why a person is asked, the agent's explanation (marked untrusted), technical details, the decision.
2. **Nothing is left out.** A field without wording of its own is listed as "Other setting". Long values say how much is missing.
3. **No guessing.** If the payload has an unknown shape, or the description has any warning, the exact payload opens by itself with the warning.
4. **Names the agent chose are kept apart.** Paths, branches and tools are quoted in the sentence. Fields of a request body are in their own box, so they can't pose as Reinly's facts.
5. **Hidden characters are made visible**, and the site shown is the one the address really goes to.
6. **The payload and hash stay one click away.** The code for a flagged approval is only shown there, so nobody can approve one without opening them.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **Description derived in the dashboard (chosen)** | Clear for everyone; no change to the API or the decision path; easy to test | A wrong description could mislead, so rules 2 and 3 matter. Slack and webhooks don't get it |
| Raw payload first (before) | Nothing between the approver and the truth | Many admins can't read it, so they approve blindly (T-09) |
| Description built by the API | One wording for every channel | A larger change with a new API field. Possible later |
| Summary written by the agent or an AI model | Reads naturally | The agent could describe a dangerous action as harmless (T-10). Rejected |

## Consequences

- A new action type or field needs wording in `dashboard/src/lib/describeAction.ts`. Tests fail when a type in the action schema or a default risk rule has none.
- SQL and shell commands are shown, not interpreted: the page says "add, change or delete data", never "deletes 3 rows".
- For requests that aren't flagged, an approver can decide without opening the payload. The facts carry every value, but this is the point to weigh at review.
- To reverse it, start with the technical details open.
