# 2.1.8 — Multi-Agent and Collaboration Identity Model

Status: DRAFT for design review (M1). Answers the proposed default of OQ-11; mitigates T-14, T-15 and T-25.

## 1. Concepts

| Concept | Definition |
|---|---|
| **Tenant** | The organisation that owns everything. One per install in the MVP, but every row carries `tenant_id` (NFR-22). |
| **Agent** | A registered identity with its own credentials, owner (a human user), roles, status and enforcement mode. |
| **Agent team** | A tree of agents: one **root** agent with **child** agents. Example: a CrewAI crew where the "manager" is the root and "researcher" and "coder" are children. |
| **Owner** | The human user accountable for an agent. Used for notifications and the no-self-approval rule. |
| **Session** | One run of an agent (`context.session_id`). It groups actions for the dashboard and is not used for authorisation. |
| **Delegation** | Agent A asks agent B to do something on its behalf (B performs the action). |

## 2. Rules

1. **Every agent authenticates as itself.** Child agents get their own API keys. Sharing one key across a crew is discouraged and flagged on the dashboard ("shared credential" warning when one key is used from many session IDs at once).
2. **Permissions narrow down the tree:** `effective_permissions(child) = granted(child) ∩ effective_permissions(parent)`. A child can never do more than its parent, even if an admin grants the child a broad role by mistake. The API warns about grants that will have no effect.
3. **Status flows down:** suspending or deactivating an agent suspends all its descendants (US-AUTH-05). Resuming a parent does **not** resume children that were suspended individually.
4. **Depth limit:** 3 levels (root → child → grandchild) in the MVP, to keep evaluation cheap and the UI readable.
5. **Policies can target teams:** a policy scope can name an agent, a role, or `team: <root agent id>` (applies to the root and all descendants).
6. **Rate limits and budgets** apply per agent and, optionally, per team (US-RISK-06, US-COST-03), so a crew can't get around a limit by spreading work across children.

## 3. Delegation

Agents in a team often ask each other to act ("coder, write this file"). Who is responsible for the resulting action?

- The **acting agent** (the one that sends the proposal) is the subject: it must be authenticated and permitted.
- When the SDK knows about a delegation (framework adapters can see the call chain), it adds `context.delegation_chain: ["agt_root", "agt_manager"]`, listing who asked, oldest first.
- **Evaluation uses the intersection:** the action must be permitted for the acting agent **and** for every agent in the delegation chain that belongs to the same tenant. This stops a low-privilege agent from getting a high-privilege agent to do its work (T-15, confused deputy).
- The delegation chain is agent-supplied and therefore **untrusted for granting**. It can only *remove* permissions, never add them. A forged or missing chain can't escalate privileges: the worst case is that the acting agent's own permissions apply.
- The dashboard shows the chain on the action detail, and the audit log keeps it.

## 4. Data model (summary; full DDL in `database/schema.sql`)

```
agents(id, tenant_id, parent_id → agents.id, root_id → agents.id, depth, name, owner_user_id,
       status, enforcement_mode, max_advisory_category, framework, version, tags, metadata)
agent_credentials(id, agent_id, key_prefix, key_hash, created_at, expires_at, revoked_at)
agent_roles(agent_id, role_id)
```

`root_id` and `depth` are stored (denormalised) so "suspend the team" and team-scoped policies are single indexed queries.

## 5. Inter-agent messages (out of scope for the MVP)

Reinly governs **actions on resources**. Messages between agents (ASI07, insecure inter-agent communication) are not intercepted in the MVP. An agent framework's internal messages are not actions. If a team wants inter-agent messages governed, they can be modelled as actions of type `other` with `target.kind: "agent"`, so policies and risk can apply. A first-class "agent message" type is a candidate for after v1.0.
