# Multi-tenancy: organisations and isolation (task 18.13)

- **Status:** implemented and tested, 2026-12-22.
- **Related:** OQ-02 and OQ-04 (first customers, self-hosted vs SaaS), threat T-14, `docs/security/threat-model.md`.

## 1. Model

A **tenant is one organisation**. Every tenant-owned row carries `tenant_id`: agents, keys, actions, decisions, approvals, policies, risk configuration, targets and labels, kill-switch state, budgets, usage, alert rules, the audit log and dashboard users.

Each tenant has its own:

- policy set and risk configuration, both versioned per tenant (a new tenant starts with the default policy pack);
- audit hash chain and signed checkpoints, so one tenant's log verifies on its own and can be exported or retained without the others;
- global kill switch, which stops only that tenant's agents;
- per-minute proposal quota (#96);
- dashboard users and roles. A user belongs to exactly one tenant, and their token carries it.

**Identity decides the tenant.** An agent's tenant comes from its API key, and a user's from their session. No request field can name a tenant.

**Ids are random and global** (`agt_…`, `act_…`; ULIDs). They are never sequential per tenant, so they can't be guessed or enumerated.

## 2. Isolation rules

1. Every query that reads or changes tenant data filters on the caller's tenant (`get_in_tenant`, and `tenant_id ==` in every list query).
2. **Another tenant's object is "not found" (404), never "forbidden" (403).** A 403 would confirm that the id exists.
3. Background workers take the tenant from the row they process, never from configuration. Examples: sealing, sweeping approvals, retention, alert rules.
4. Caches are keyed by a version id that is unique across tenants (policy set, risk configuration), or by tenant id (kill switch).

`backend/tests/integration/test_tenant_isolation.py` enforces rules 1 and 2 for the whole API:

- **Setup.** Tenant A gets one of everything that has an id in a URL: an agent and its key, a pending action and its approval, a policy, a budget, an alert rule and an audit job.
- **Check.** Tenant B's SuperAdmin and B's agent call **every** id-bearing operation in the OpenAPI file with A's ids. Each must answer 404, and A's objects must be unchanged afterwards.
- **Coverage.** The operations are read from the OpenAPI file, so a new endpoint is covered without anyone remembering to add it.
- **Lists.** B's lists never contain A's objects. A positive control checks that A's lists do.
- **Kill switch.** One tenant's global stop doesn't stop another tenant.

## 3. Provisioning

```bash
python -m reinly_server.tenancy.cli create --name acme     # tenant + default policy pack
python -m reinly_server.auth.cli create-user --tenant acme --email admin@acme.example \
    --role superadmin --name "Acme admin"                  # prints a one-time password
python -m reinly_server.tenancy.cli list
```

## 4. What is per deployment, not per tenant

| Setting | Why | Consequence |
|---|---|---|
| SSO (`REINLY_OIDC_*`) | One IdP per deployment in Phase 17 | SSO users are created in a single tenant. Several organisations on one deployment can't each bring their own IdP |
| Slack (`REINLY_SLACK_TENANT_ID`) | One Slack app per deployment | Slack approvals serve one tenant |
| SIEM export | One destination per deployment | All tenants' audit entries go to the same SIEM; each entry carries its `tenant_id` |
| Approval webhook | One URL per deployment | Same |
| Gateway credentials | Stored per tenant in the vault, but the gateway host is shared | A gateway compromise affects every tenant on it |

For a hosted, multi-organisation service, these would need per-tenant configuration. That's a follow-up, decided with OQ-04. For the self-hosted, single-organisation deployments in scope (OQ-04 recommendation), a deployment usually has one tenant, and the table above doesn't matter.

## 5. Not built (options for later)

- **Workspaces** (teams or projects inside one organisation). Today, agent teams (parent and child agents) and policy scopes by role or agent cover most of this need. A `workspace_id` on agents, policies and dashboard roles would be the next step, if pilots ask for it.
- **PostgreSQL row-level security** as defence in depth. With `SET LOCAL reinly.tenant_id` per transaction and RLS policies on every tenant table, a query that forgot its tenant filter would return nothing instead of another tenant's rows. It needs every background worker to set the tenant per transaction, and a measurement of its cost on the decision path. Recommended before any shared hosted deployment; it needs an ADR.
- **A tenant-management API and dashboard screen.** Provisioning is CLI-only for now.
