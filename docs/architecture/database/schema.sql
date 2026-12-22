-- Reinly database schema — design reference (task 2.2.1), PostgreSQL 16.
--
-- This is the target schema for the MVP. The real migrations (Alembic, 3.1.4 onward) are
-- written per phase and must converge to this design; changes to the design go through
-- a PR that updates this file and DATABASE_DESIGN.md.
--
-- Conventions
--   * IDs are text: "<prefix>_" + ULID (26 chars, Crockford base32), e.g. agt_01JF...
--   * Every business table has tenant_id (NFR-22), even though MVP is single-tenant.
--   * Timestamps are timestamptz in UTC.
--   * Two schemas: reinly (control plane) and gateway (data plane, gateway role only).
--
-- Verified by scripts/validate_design.py --db (applies this file to a scratch database
-- and runs the append-only / state checks).

BEGIN;

CREATE SCHEMA IF NOT EXISTS reinly;
CREATE SCHEMA IF NOT EXISTS gateway;

-- ===================================================================== roles
-- Application roles (NOLOGIN groups; deploy-time login users are members).
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reinly_app')      THEN CREATE ROLE reinly_app NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reinly_sealer')   THEN CREATE ROLE reinly_sealer NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reinly_gateway')  THEN CREATE ROLE reinly_gateway NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reinly_readonly') THEN CREATE ROLE reinly_readonly NOLOGIN; END IF;
END $$;

-- ===================================================================== enums
CREATE TYPE reinly.agent_status        AS ENUM ('active', 'suspended', 'deactivated');
CREATE TYPE reinly.enforcement_mode    AS ENUM ('gateway', 'advisory');
CREATE TYPE reinly.risk_category       AS ENUM ('LOW', 'MEDIUM', 'HIGH', 'PROHIBITED');
CREATE TYPE reinly.user_role           AS ENUM ('superadmin', 'approver', 'auditor');
CREATE TYPE reinly.user_status         AS ENUM ('active', 'disabled');
CREATE TYPE reinly.action_type         AS ENUM (
  'file_read', 'file_write', 'file_modify', 'file_delete', 'terminal_exec',
  'db_query', 'db_write', 'api_call', 'git_commit', 'git_push', 'other');
CREATE TYPE reinly.action_status       AS ENUM (
  'proposed', 'evaluating', 'pending_approval', 'approved', 'rejected',
  'blocked', 'executing', 'succeeded', 'failed', 'cancelled');
CREATE TYPE reinly.decision_outcome    AS ENUM ('allow', 'require_approval', 'require_flagged_approval', 'deny');
CREATE TYPE reinly.approval_status     AS ENUM ('pending', 'approved', 'rejected', 'expired', 'cancelled', 'consumed');
CREATE TYPE reinly.approval_vote       AS ENUM ('approve', 'reject');
CREATE TYPE reinly.execution_status    AS ENUM ('succeeded', 'failed', 'timeout', 'cancelled');
CREATE TYPE reinly.result_source       AS ENUM ('gateway', 'agent');
CREATE TYPE reinly.policy_kind         AS ENUM ('Policy', 'Role');
CREATE TYPE reinly.target_kind         AS ENUM ('file', 'terminal', 'database', 'http', 'git', 'other');
CREATE TYPE reinly.sensitivity         AS ENUM ('public', 'internal', 'confidential', 'restricted');
CREATE TYPE reinly.environment         AS ENUM ('production', 'staging', 'dev');
CREATE TYPE reinly.actor_type          AS ENUM ('agent', 'user', 'system');

-- ===================================================================== tenants & users
CREATE TABLE reinly.tenants (
  id                              text PRIMARY KEY CHECK (id ~ '^ten_[0-9A-HJKMNP-TV-Z]{26}$'),
  name                            text NOT NULL,
  current_policy_set_version_id   text,          -- FK added below (circular)
  current_risk_config_version_id  text,          -- FK added below (circular)
  created_at                      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE reinly.users (
  id                  text PRIMARY KEY CHECK (id ~ '^usr_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id           text NOT NULL REFERENCES reinly.tenants(id),
  email               text NOT NULL CHECK (email = lower(email)),
  display_name        text NOT NULL,
  password_hash       text,                                  -- argon2id; NULL when SSO-only (beta)
  role                reinly.user_role NOT NULL,
  status              reinly.user_status NOT NULL DEFAULT 'active',
  failed_login_count  integer NOT NULL DEFAULT 0,
  locked_until        timestamptz,
  created_at          timestamptz NOT NULL DEFAULT now(),
  last_login_at       timestamptz,
  erased_at           timestamptz,                           -- personal data erased (18.7)
  UNIQUE (tenant_id, email)
);

CREATE TABLE reinly.user_sessions (
  id                  text PRIMARY KEY CHECK (id ~ '^ses_[0-9A-HJKMNP-TV-Z]{26}$'),
  user_id             text NOT NULL REFERENCES reinly.users(id),
  refresh_token_hash  bytea NOT NULL UNIQUE,                 -- SHA-256 of the refresh token
  created_at          timestamptz NOT NULL DEFAULT now(),
  expires_at          timestamptz NOT NULL,
  revoked_at          timestamptz,
  user_agent          text,
  ip                  inet
);
CREATE INDEX user_sessions_user_idx ON reinly.user_sessions (user_id) WHERE revoked_at IS NULL;

-- ===================================================================== agents
CREATE TABLE reinly.agents (
  id                     text PRIMARY KEY CHECK (id ~ '^agt_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id              text NOT NULL REFERENCES reinly.tenants(id),
  name                   text NOT NULL,
  description            text,
  owner_user_id          text NOT NULL REFERENCES reinly.users(id),
  parent_id              text REFERENCES reinly.agents(id),
  root_id                text NOT NULL REFERENCES reinly.agents(id),   -- = id for root agents
  depth                  smallint NOT NULL DEFAULT 0 CHECK (depth BETWEEN 0 AND 2),
  status                 reinly.agent_status NOT NULL DEFAULT 'active',
  status_reason          text,
  status_changed_by      text REFERENCES reinly.users(id),
  status_changed_at      timestamptz,
  enforcement_mode       reinly.enforcement_mode NOT NULL DEFAULT 'gateway',
  max_advisory_category  reinly.risk_category NOT NULL DEFAULT 'MEDIUM'
                           CHECK (max_advisory_category IN ('LOW', 'MEDIUM', 'HIGH')),
  framework              text,
  framework_version      text,
  tags                   text[] NOT NULL DEFAULT '{}',
  metadata               jsonb NOT NULL DEFAULT '{}',
  created_by             text REFERENCES reinly.users(id),
  created_at             timestamptz NOT NULL DEFAULT now(),
  updated_at             timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, name),
  CHECK ((parent_id IS NULL AND depth = 0 AND root_id = id) OR (parent_id IS NOT NULL AND depth > 0))
);
CREATE INDEX agents_root_idx   ON reinly.agents (root_id);
CREATE INDEX agents_parent_idx ON reinly.agents (parent_id);

CREATE TABLE reinly.agent_credentials (
  id            text PRIMARY KEY CHECK (id ~ '^key_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id     text NOT NULL REFERENCES reinly.tenants(id),
  agent_id      text NOT NULL REFERENCES reinly.agents(id),
  key_prefix    text NOT NULL UNIQUE,      -- first 12 chars of the key ("rk_live_abcd"), for lookup and display
  key_hash      bytea NOT NULL,            -- HMAC-SHA-256(server pepper, key); keys are 256-bit random so no slow hash needed
  created_at    timestamptz NOT NULL DEFAULT now(),
  expires_at    timestamptz,
  revoked_at    timestamptz,
  last_used_at  timestamptz
);
CREATE INDEX agent_credentials_agent_idx ON reinly.agent_credentials (agent_id) WHERE revoked_at IS NULL;

-- ===================================================================== registry of targets
-- Names agents may reference (file roots, sandboxes, connections, repos, credential refs,
-- HTTP hosts) with labels used by policy and risk. No secrets here (they're in gateway.*).
CREATE TABLE reinly.targets (
  id             text PRIMARY KEY CHECK (id ~ '^tgt_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id      text NOT NULL REFERENCES reinly.tenants(id),
  kind           reinly.target_kind NOT NULL,
  name           text NOT NULL,                  -- 'workspace', 'default', 'app_db', 'reinly', 'api.example.com'
  sensitivity    reinly.sensitivity NOT NULL DEFAULT 'internal',
  environment    reinly.environment,
  config         jsonb NOT NULL DEFAULT '{}',    -- non-secret config, e.g. protected_branches, allowed_methods
  executor_ready boolean NOT NULL DEFAULT false, -- gateway has an executor + credentials for it
  created_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, kind, name)
);

-- Finer-grained sensitivity/environment labels by resource pattern (e.g. file:workspace:secrets/**).
CREATE TABLE reinly.resource_labels (
  id           text PRIMARY KEY CHECK (id ~ '^rsl_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id    text NOT NULL REFERENCES reinly.tenants(id),
  pattern      text NOT NULL,
  sensitivity  reinly.sensitivity,
  environment  reinly.environment,
  priority     integer NOT NULL DEFAULT 100,
  description  text,
  UNIQUE (tenant_id, pattern)
);

-- ===================================================================== policies & roles
CREATE TABLE reinly.policy_documents (
  id               text PRIMARY KEY CHECK (id ~ '^pol_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id        text NOT NULL REFERENCES reinly.tenants(id),
  kind             reinly.policy_kind NOT NULL,
  name             text NOT NULL,
  deleted_at       timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, kind, name)
);

CREATE TABLE reinly.policy_document_versions (
  id            text PRIMARY KEY CHECK (id ~ '^pdv_[0-9A-HJKMNP-TV-Z]{26}$'),
  document_id   text NOT NULL REFERENCES reinly.policy_documents(id),
  version       integer NOT NULL CHECK (version > 0),
  content       jsonb NOT NULL,       -- validated against policy.schema.json
  source_yaml   text,                 -- as submitted, for diffs in the UI
  change_note   text,
  created_by    text REFERENCES reinly.users(id),
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (document_id, version)
);

-- An immutable snapshot of every document version in force. Decisions reference it (NFR-12).
CREATE TABLE reinly.policy_set_versions (
  id                     text PRIMARY KEY CHECK (id ~ '^psv_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id              text NOT NULL REFERENCES reinly.tenants(id),
  version                integer NOT NULL CHECK (version > 0),
  document_version_ids   text[] NOT NULL,
  created_by             text REFERENCES reinly.users(id),
  created_at             timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, version)
);

CREATE TABLE reinly.agent_roles (
  agent_id          text NOT NULL REFERENCES reinly.agents(id) ON DELETE CASCADE,
  role_document_id  text NOT NULL REFERENCES reinly.policy_documents(id),
  granted_by        text REFERENCES reinly.users(id),
  granted_at        timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (agent_id, role_document_id)
);

CREATE TABLE reinly.risk_config_versions (
  id          text PRIMARY KEY CHECK (id ~ '^rcv_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id   text NOT NULL REFERENCES reinly.tenants(id),
  version     integer NOT NULL CHECK (version > 0),
  content     jsonb NOT NULL,         -- RiskConfig document (risk/default-weights.yaml)
  change_note text,
  created_by  text REFERENCES reinly.users(id),
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, version)
);

ALTER TABLE reinly.tenants
  ADD CONSTRAINT tenants_policy_set_fk  FOREIGN KEY (current_policy_set_version_id)  REFERENCES reinly.policy_set_versions(id),
  ADD CONSTRAINT tenants_risk_config_fk FOREIGN KEY (current_risk_config_version_id) REFERENCES reinly.risk_config_versions(id);

-- ===================================================================== actions & decisions
CREATE TABLE reinly.actions (
  id                 text PRIMARY KEY CHECK (id ~ '^act_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id          text NOT NULL REFERENCES reinly.tenants(id),
  agent_id           text NOT NULL REFERENCES reinly.agents(id),
  type               reinly.action_type NOT NULL,
  resource           text NOT NULL,                         -- unified resource string (08-policy-language §2)
  status             reinly.action_status NOT NULL DEFAULT 'proposed',
  reason_code        text,                                  -- catalogue in 11-errors-and-exceptions.md
  enforcement_mode   reinly.enforcement_mode NOT NULL,
  action_hash        text NOT NULL CHECK (action_hash ~ '^sha256:[0-9a-f]{64}$'),
  canonical_action   jsonb NOT NULL,                        -- normalised hashed payload (not redacted; restricted access)
  context            jsonb NOT NULL DEFAULT '{}',           -- untrusted, not hashed
  session_id         text,
  parent_action_id   text REFERENCES reinly.actions(id),
  delegation_chain   text[] NOT NULL DEFAULT '{}',
  idempotency_key    text,
  auto_execute_on_approval boolean NOT NULL DEFAULT false,
  received_at        timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  completed_at       timestamptz,
  parameters_purged_at timestamptz,                         -- retention removed parameters/context/result (18.7)
  CHECK ((status IN ('rejected', 'blocked', 'succeeded', 'failed', 'cancelled')) = (completed_at IS NOT NULL))
);
CREATE UNIQUE INDEX actions_idempotency_uq ON reinly.actions (agent_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX actions_tenant_time_idx ON reinly.actions (tenant_id, received_at DESC);
CREATE INDEX actions_agent_time_idx  ON reinly.actions (agent_id, received_at DESC);
CREATE INDEX actions_open_idx        ON reinly.actions (status, updated_at)
  WHERE status IN ('proposed', 'evaluating', 'pending_approval', 'approved', 'executing');
CREATE INDEX actions_session_idx     ON reinly.actions (session_id) WHERE session_id IS NOT NULL;
CREATE INDEX ix_actions_retention    ON reinly.actions (completed_at)
  WHERE completed_at IS NOT NULL AND parameters_purged_at IS NULL;
CREATE INDEX ix_actions_agent_pending ON reinly.actions (agent_id) WHERE status = 'pending_approval';  -- quota (18.14)

-- Legal status transitions (5.1.8), enforced in the database as a second line of defence.
CREATE TABLE reinly.action_status_transitions (
  from_status reinly.action_status NOT NULL,
  to_status   reinly.action_status NOT NULL,
  PRIMARY KEY (from_status, to_status)
);
INSERT INTO reinly.action_status_transitions (from_status, to_status) VALUES
  ('proposed', 'evaluating'), ('proposed', 'blocked'),
  ('evaluating', 'blocked'), ('evaluating', 'approved'), ('evaluating', 'pending_approval'),
  ('pending_approval', 'approved'), ('pending_approval', 'rejected'), ('pending_approval', 'cancelled'),
  ('approved', 'executing'), ('approved', 'cancelled'), ('approved', 'rejected'),
  ('executing', 'succeeded'), ('executing', 'failed'), ('executing', 'cancelled');

-- Immutable payload, with one exception (18.7): a finished action's parameters may be
-- replaced once by {"_purged": true} together with parameters_purged_at.
CREATE FUNCTION reinly.guard_action_update() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  purge boolean := OLD.completed_at IS NOT NULL
    AND OLD.parameters_purged_at IS NULL
    AND NEW.parameters_purged_at IS NOT NULL
    AND NEW.canonical_action = jsonb_set(OLD.canonical_action, '{parameters}', '{"_purged": true}'::jsonb);
BEGIN
  IF NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id OR NEW.agent_id <> OLD.agent_id
     OR NEW.type <> OLD.type OR NEW.action_hash <> OLD.action_hash
     OR (NEW.canonical_action <> OLD.canonical_action AND NOT purge)
     OR NEW.received_at <> OLD.received_at
     OR (OLD.parameters_purged_at IS NOT NULL AND NEW.parameters_purged_at IS DISTINCT FROM OLD.parameters_purged_at)
     OR (NEW.parameters_purged_at IS NOT NULL AND OLD.parameters_purged_at IS NULL AND NOT purge) THEN
    RAISE EXCEPTION 'immutable action fields cannot change (action %)', OLD.id USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.status <> OLD.status AND NOT EXISTS (
       SELECT 1 FROM reinly.action_status_transitions t
       WHERE t.from_status = OLD.status AND t.to_status = NEW.status) THEN
    RAISE EXCEPTION 'illegal action status transition % -> % (action %)', OLD.status, NEW.status, OLD.id
      USING ERRCODE = 'check_violation';
  END IF;
  NEW.updated_at := now();
  RETURN NEW;
END $$;
CREATE TRIGGER actions_guard BEFORE UPDATE ON reinly.actions
  FOR EACH ROW EXECUTE FUNCTION reinly.guard_action_update();

CREATE TABLE reinly.decisions (
  id                       text PRIMARY KEY CHECK (id ~ '^dec_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id                text NOT NULL REFERENCES reinly.tenants(id),
  action_id                text NOT NULL UNIQUE REFERENCES reinly.actions(id),
  outcome                  reinly.decision_outcome NOT NULL,
  category                 reinly.risk_category NOT NULL,
  risk_score               smallint NOT NULL CHECK (risk_score BETWEEN 0 AND 100),
  reason_code              text,
  risk_explanation         jsonb NOT NULL,     -- 07-risk-model §5
  matched_rules            jsonb NOT NULL,     -- [{policy, version, rule_id, effect, enforcement}]
  policy_set_version_id    text NOT NULL REFERENCES reinly.policy_set_versions(id),
  risk_config_version_id   text NOT NULL REFERENCES reinly.risk_config_versions(id),
  evaluation_ms            real NOT NULL,
  decided_at               timestamptz NOT NULL DEFAULT now(),
  CHECK ((outcome = 'deny') = (category = 'PROHIBITED')
         OR (outcome = 'deny' AND coalesce(reason_code, '') = 'GATEWAY_MODE_REQUIRED'))
);
CREATE INDEX decisions_tenant_cat_idx ON reinly.decisions (tenant_id, category, decided_at DESC);

-- ===================================================================== approvals
CREATE TABLE reinly.approvals (
  id                     text PRIMARY KEY CHECK (id ~ '^apr_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id              text NOT NULL REFERENCES reinly.tenants(id),
  action_id              text NOT NULL UNIQUE REFERENCES reinly.actions(id),
  decision_id            text NOT NULL REFERENCES reinly.decisions(id),
  action_hash            text NOT NULL CHECK (action_hash ~ '^sha256:[0-9a-f]{64}$'),
  nonce                  bytea NOT NULL CHECK (length(nonce) = 16),
  status                 reinly.approval_status NOT NULL DEFAULT 'pending',
  flagged                boolean NOT NULL DEFAULT false,
  required_approvals     smallint NOT NULL DEFAULT 1 CHECK (required_approvals BETWEEN 1 AND 3),
  forbid_owner_approval  boolean NOT NULL DEFAULT false,
  outside_agent_roles    boolean NOT NULL DEFAULT false,   -- approval would grant beyond the agent's roles (08 §5)
  created_at             timestamptz NOT NULL DEFAULT now(),
  expires_at             timestamptz NOT NULL,
  decided_at             timestamptz,
  consumed_at            timestamptz,
  final_reason           text,
  CHECK (expires_at > created_at)
);
CREATE INDEX approvals_pending_idx ON reinly.approvals (tenant_id, expires_at) WHERE status = 'pending';

CREATE TABLE reinly.approval_decisions (
  id              text PRIMARY KEY CHECK (id ~ '^apd_[0-9A-HJKMNP-TV-Z]{26}$'),
  approval_id     text NOT NULL REFERENCES reinly.approvals(id),
  user_id         text NOT NULL REFERENCES reinly.users(id),
  vote            reinly.approval_vote NOT NULL,
  reason          text,
  confirmation_ok boolean NOT NULL DEFAULT false,
  decided_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (approval_id, user_id)
);

-- ===================================================================== execution
CREATE TABLE reinly.execution_tokens (
  jti           text PRIMARY KEY,
  tenant_id     text NOT NULL REFERENCES reinly.tenants(id),
  action_id     text NOT NULL REFERENCES reinly.actions(id),
  decision_id   text NOT NULL REFERENCES reinly.decisions(id),
  approval_id   text REFERENCES reinly.approvals(id),
  key_id        text NOT NULL,
  issued_at     timestamptz NOT NULL DEFAULT now(),
  expires_at    timestamptz NOT NULL,
  revoked_at    timestamptz
);
CREATE INDEX execution_tokens_action_idx ON reinly.execution_tokens (action_id);

CREATE TABLE reinly.executions (
  id             text PRIMARY KEY CHECK (id ~ '^exe_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id      text NOT NULL REFERENCES reinly.tenants(id),
  action_id      text NOT NULL UNIQUE REFERENCES reinly.actions(id),
  token_jti      text REFERENCES reinly.execution_tokens(jti),    -- NULL for agent-reported (advisory)
  source         reinly.result_source NOT NULL,
  status         reinly.execution_status NOT NULL,
  started_at     timestamptz NOT NULL,
  finished_at    timestamptz NOT NULL,
  duration_ms    integer GENERATED ALWAYS AS ((extract(epoch FROM (finished_at - started_at)) * 1000)::integer) STORED,
  exit_code      integer,
  http_status    smallint,
  rows_affected  bigint,
  result         jsonb NOT NULL DEFAULT '{}',   -- stdout/stderr/body excerpts, truncated to 64 KiB, scrubbed
  error_code     text,
  CHECK ((source = 'gateway') = (token_jti IS NOT NULL)),
  CHECK (finished_at >= started_at)
);

-- ===================================================================== kill switch
CREATE TABLE reinly.kill_switch_state (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id     text NOT NULL REFERENCES reinly.tenants(id),
  agent_id      text REFERENCES reinly.agents(id),     -- NULL = global switch
  engaged       boolean NOT NULL,
  reason        text NOT NULL,
  changed_by    text NOT NULL REFERENCES reinly.users(id),
  changed_at    timestamptz NOT NULL DEFAULT now()
);
-- Current state = latest row per (tenant, agent); history is kept (append-only by convention, audited).
CREATE INDEX kill_switch_latest_idx ON reinly.kill_switch_state (tenant_id, agent_id, changed_at DESC);

-- ===================================================================== audit log
-- Append-only, hash-chained (10-audit-integrity.md). Rows are inserted by the app with
-- hash = NULL and sealed (chain_index, prev_hash, hash) by the sealer shortly after.
CREATE TABLE reinly.audit_log (
  id            bigint GENERATED ALWAYS AS IDENTITY,
  tenant_id     text NOT NULL,
  occurred_at   timestamptz NOT NULL DEFAULT now(),
  event_type    text NOT NULL,              -- e.g. action.proposed, approval.decided, policy.changed
  actor_type    reinly.actor_type NOT NULL,
  actor_id      text NOT NULL,
  subject_type  text NOT NULL,              -- action | agent | approval | policy | user | kill_switch | ...
  subject_id    text NOT NULL,
  request_id    text,
  data          jsonb NOT NULL DEFAULT '{}',  -- redacted payload
  chain_index   bigint,
  prev_hash     bytea,
  hash          bytea,
  sealed_at     timestamptz,
  PRIMARY KEY (id, occurred_at),
  CHECK ((chain_index IS NULL) = (hash IS NULL) AND (hash IS NULL) = (sealed_at IS NULL))
) PARTITION BY RANGE (occurred_at);

CREATE TABLE reinly.audit_log_default PARTITION OF reinly.audit_log DEFAULT;
-- Monthly partitions are created ahead of time by a maintenance job, e.g.:
CREATE TABLE reinly.audit_log_2027_01 PARTITION OF reinly.audit_log
  FOR VALUES FROM ('2027-01-01') TO ('2027-02-01');

CREATE INDEX audit_log_unsealed_idx ON reinly.audit_log (tenant_id, id) WHERE hash IS NULL;
CREATE INDEX audit_log_chain_idx    ON reinly.audit_log (tenant_id, chain_index);
CREATE INDEX audit_log_subject_idx  ON reinly.audit_log (subject_type, subject_id, occurred_at DESC);

CREATE TABLE reinly.audit_chain_heads (
  tenant_id     text PRIMARY KEY REFERENCES reinly.tenants(id),
  last_index    bigint NOT NULL DEFAULT 0,
  last_hash     bytea NOT NULL DEFAULT '\x0000000000000000000000000000000000000000000000000000000000000000',
  updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE reinly.audit_checkpoints (
  tenant_id     text NOT NULL REFERENCES reinly.tenants(id),
  chain_index   bigint NOT NULL,
  hash          bytea NOT NULL,
  key_id        text NOT NULL,
  signature     bytea NOT NULL,            -- Ed25519 over "reinly-audit-checkpoint|tenant|index|hex(hash)"
  created_at    timestamptz NOT NULL DEFAULT now(),
  exported_to   text,                      -- optional external anchor (SIEM, object storage with retention lock)
  PRIMARY KEY (tenant_id, chain_index)
);

CREATE FUNCTION reinly.audit_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
    RAISE EXCEPTION 'audit_log is append-only (% refused)', TG_OP USING ERRCODE = 'insufficient_privilege';
  END IF;
  -- UPDATE: only the one-time sealing of an unsealed row is allowed.
  IF OLD.hash IS NOT NULL THEN
    RAISE EXCEPTION 'audit_log row % is sealed and immutable', OLD.id USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id OR NEW.occurred_at <> OLD.occurred_at
     OR NEW.event_type <> OLD.event_type OR NEW.actor_type <> OLD.actor_type OR NEW.actor_id <> OLD.actor_id
     OR NEW.subject_type <> OLD.subject_type OR NEW.subject_id <> OLD.subject_id
     OR NEW.request_id IS DISTINCT FROM OLD.request_id OR NEW.data <> OLD.data
     OR NEW.hash IS NULL THEN
    RAISE EXCEPTION 'audit_log row % may only be sealed, not modified', OLD.id USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER audit_log_no_update BEFORE UPDATE OR DELETE ON reinly.audit_log
  FOR EACH ROW EXECUTE FUNCTION reinly.audit_guard();
CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON reinly.audit_log
  FOR EACH STATEMENT EXECUTE FUNCTION reinly.audit_guard();

-- ===================================================================== events & integrations
CREATE TABLE reinly.outbox_events (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id     text NOT NULL,
  stream        text NOT NULL,          -- 'tenant:{id}:feed' | 'agent:{id}:control'
  event_type    text NOT NULL,          -- 09-live-events.md
  payload       jsonb NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  published_at  timestamptz
);
CREATE INDEX outbox_unpublished_idx ON reinly.outbox_events (id) WHERE published_at IS NULL;

CREATE TABLE reinly.webhooks (
  id            text PRIMARY KEY CHECK (id ~ '^whk_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id     text NOT NULL REFERENCES reinly.tenants(id),
  url           text NOT NULL CHECK (url ~ '^https://'),
  secret_ref    text NOT NULL,          -- signing secret lives in the deployment secret store
  event_types   text[] NOT NULL,
  enabled       boolean NOT NULL DEFAULT true,
  created_by    text REFERENCES reinly.users(id),
  created_at    timestamptz NOT NULL DEFAULT now()
);

-- ===================================================================== cost (beta, Phase 15)
-- Implemented by migration 0011; docs/architecture/22-cost-tracker.md.
CREATE TABLE reinly.model_pricing (
  id                 text PRIMARY KEY CHECK (id ~ '^prc_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id          text NOT NULL REFERENCES reinly.tenants(id),
  provider           text NOT NULL,                -- lower case
  model              text NOT NULL,                -- lower case; matches by exact name or prefix
  input_per_mtok     numeric(12, 6) NOT NULL CHECK (input_per_mtok >= 0),   -- USD per 1M tokens
  output_per_mtok    numeric(12, 6) NOT NULL CHECK (output_per_mtok >= 0),
  effective_from     timestamptz NOT NULL DEFAULT now(),   -- new price = new row (history kept)
  change_note        text,
  created_by         text REFERENCES reinly.users(id),
  created_at         timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, provider, model, effective_from)
);

CREATE TABLE reinly.llm_usage (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id       text NOT NULL REFERENCES reinly.tenants(id),
  agent_id        text NOT NULL REFERENCES reinly.agents(id),
  action_id       text REFERENCES reinly.actions(id),
  source          text NOT NULL CHECK (source IN ('sdk', 'gateway')),
  provider        text NOT NULL,
  model           text NOT NULL,
  input_tokens    integer NOT NULL CHECK (input_tokens >= 0),
  output_tokens   integer NOT NULL CHECK (output_tokens >= 0),
  cost_usd        numeric(20, 10),                 -- NULL = no price yet; priced when one is added
  pricing_id      text REFERENCES reinly.model_pricing(id),
  occurred_at     timestamptz NOT NULL,
  received_at     timestamptz NOT NULL DEFAULT now(),
  CHECK ((cost_usd IS NULL) = (pricing_id IS NULL))
);
CREATE INDEX ix_llm_usage_tenant_id_occurred_at ON reinly.llm_usage (tenant_id, occurred_at);
CREATE INDEX ix_llm_usage_agent_id_occurred_at ON reinly.llm_usage (agent_id, occurred_at);
CREATE INDEX ix_llm_usage_unpriced ON reinly.llm_usage (tenant_id, provider, model) WHERE cost_usd IS NULL;

CREATE TABLE reinly.agent_budgets (
  agent_id        text PRIMARY KEY REFERENCES reinly.agents(id),
  tenant_id       text NOT NULL REFERENCES reinly.tenants(id),
  daily_usd       numeric(12, 2) CHECK (daily_usd > 0),      -- UTC day
  monthly_usd     numeric(12, 2) CHECK (monthly_usd > 0),    -- UTC calendar month
  alert_percent   smallint NOT NULL DEFAULT 80 CHECK (alert_percent BETWEEN 1 AND 100),
  auto_suspend    boolean NOT NULL DEFAULT false,
  updated_by      text NOT NULL REFERENCES reinly.users(id),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  CHECK (daily_usd IS NOT NULL OR monthly_usd IS NOT NULL)
);

CREATE TABLE reinly.budget_alerts (      -- one row per agent, period, level: each alert fires once
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id       text NOT NULL REFERENCES reinly.tenants(id),
  agent_id        text NOT NULL REFERENCES reinly.agents(id),
  period          text NOT NULL CHECK (period IN ('day', 'month')),
  period_start    date NOT NULL,
  level           text NOT NULL CHECK (level IN ('warning', 'exceeded')),
  spent_usd       numeric(20, 10) NOT NULL,
  limit_usd       numeric(12, 2) NOT NULL,
  suspended       boolean NOT NULL DEFAULT false,
  created_at      timestamptz NOT NULL DEFAULT now(),
  notified_at     timestamptz,                     -- webhook delivered
  UNIQUE (agent_id, period, period_start, level)
);
CREATE INDEX ix_budget_alerts_unsent ON reinly.budget_alerts (created_at) WHERE notified_at IS NULL;

-- ===================================================================== integrations (Phase 17, migration 0013)
ALTER TABLE reinly.users ADD COLUMN oidc_issuer text, ADD COLUMN oidc_subject text;   -- SSO identity
ALTER TABLE reinly.users ADD CONSTRAINT uq_users_oidc_issuer_oidc_subject UNIQUE (oidc_issuer, oidc_subject);
ALTER TABLE reinly.users ADD CONSTRAINT ck_users_oidc_identity_complete
  CHECK ((oidc_issuer IS NULL) = (oidc_subject IS NULL));

CREATE TABLE reinly.slack_messages (       -- one Slack message per approval (17.9)
  approval_id text PRIMARY KEY REFERENCES reinly.approvals (id),
  tenant_id   text NOT NULL REFERENCES reinly.tenants (id),
  channel     text NOT NULL,
  ts          text NOT NULL,
  posted_at   timestamptz NOT NULL DEFAULT now(),
  closed_at   timestamptz                   -- message updated with the outcome
);
CREATE INDEX ix_slack_messages_open ON reinly.slack_messages (posted_at) WHERE closed_at IS NULL;

CREATE TABLE reinly.export_cursors (       -- SIEM export progress per destination (17.10)
  name       text PRIMARY KEY,              -- siem-http | siem-syslog
  last_id    bigint NOT NULL DEFAULT 0,     -- last audit_log.id the destination accepted
  exported   bigint NOT NULL DEFAULT 0,
  updated_at timestamptz NOT NULL DEFAULT now(),
  last_error text
);

-- ===================================================================== analytics (Phase 16, migration 0012)
CREATE INDEX ix_decisions_tenant_id_decided_at ON reinly.decisions (tenant_id, decided_at);
CREATE INDEX ix_approvals_tenant_id_created_at ON reinly.approvals (tenant_id, created_at);

-- Decisions per tenant, agent, UTC day and category. Refreshed CONCURRENTLY by a worker (needs
-- the view's owner: the role that ran the migration). Today is always counted live.
CREATE MATERIALIZED VIEW reinly.analytics_risk_daily AS
SELECT d.tenant_id, a.agent_id, (d.decided_at AT TIME ZONE 'UTC')::date AS day, d.category,
       count(*)::bigint AS actions, sum(d.risk_score)::bigint AS score_sum,
       max(d.risk_score)::smallint AS score_max
  FROM reinly.decisions d JOIN reinly.actions a ON a.id = d.action_id
 GROUP BY d.tenant_id, a.agent_id, (d.decided_at AT TIME ZONE 'UTC')::date, d.category
WITH DATA;
CREATE UNIQUE INDEX ux_analytics_risk_daily ON reinly.analytics_risk_daily (tenant_id, agent_id, day, category);

CREATE TABLE reinly.analytics_refresh (    -- when each rollup was last refreshed
  name         text PRIMARY KEY,
  refreshed_at timestamptz NOT NULL
);

CREATE TABLE reinly.alert_rules (          -- thresholds on governance metrics (16.5)
  id               text PRIMARY KEY CHECK (id ~ '^alr_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id        text NOT NULL REFERENCES reinly.tenants (id),
  name             text NOT NULL,
  metric           text NOT NULL CHECK (metric IN ('action_count', 'blocked_count', 'high_risk_count',
                     'avg_risk_score', 'pending_approvals', 'oldest_pending_approval_minutes',
                     'cost_usd', 'anomalies')),
  agent_id         text REFERENCES reinly.agents (id),       -- NULL: all agents
  threshold        numeric(14, 4) NOT NULL CHECK (threshold >= 0),
  window_minutes   integer NOT NULL DEFAULT 60 CHECK (window_minutes BETWEEN 5 AND 10080),
  cooldown_minutes integer NOT NULL DEFAULT 60 CHECK (cooldown_minutes BETWEEN 5 AND 10080),
  enabled          boolean NOT NULL DEFAULT true,
  created_by       text NOT NULL REFERENCES reinly.users (id),
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  last_fired_at    timestamptz,
  UNIQUE (tenant_id, name)
);

CREATE TABLE reinly.alert_events (         -- one row per firing; sent once to the webhook
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id   text NOT NULL REFERENCES reinly.tenants (id),
  rule_id     text NOT NULL REFERENCES reinly.alert_rules (id) ON DELETE CASCADE,
  value       numeric(20, 4) NOT NULL,
  threshold   numeric(14, 4) NOT NULL,
  detail      jsonb NOT NULL DEFAULT '{}'::jsonb,
  fired_at    timestamptz NOT NULL DEFAULT now(),
  notified_at timestamptz
);
CREATE INDEX ix_alert_events_tenant_id_fired_at ON reinly.alert_events (tenant_id, fired_at);
CREATE INDEX ix_alert_events_unsent ON reinly.alert_events (fired_at) WHERE notified_at IS NULL;

CREATE TABLE reinly.report_runs (          -- weekly summary sent (or nothing to send) per ISO week
  tenant_id text NOT NULL REFERENCES reinly.tenants (id),
  week      text NOT NULL CHECK (week ~ '^[0-9]{4}-W[0-9]{2}$'),
  sent_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, week)
);

-- ===================================================================== gateway schema (data plane)
CREATE TABLE gateway.credentials (
  id             text PRIMARY KEY CHECK (id ~ '^crd_[0-9A-HJKMNP-TV-Z]{26}$'),
  tenant_id      text NOT NULL,
  target_kind    text NOT NULL,           -- matches reinly.targets.kind
  target_name    text NOT NULL,           -- or credential_ref for api_call
  ciphertext     bytea NOT NULL,          -- AES-256-GCM(DEK, secret)
  dek_wrapped    bytea NOT NULL,          -- DEK encrypted under the KEK (envelope encryption)
  kek_id         text NOT NULL,
  created_at     timestamptz NOT NULL DEFAULT now(),
  rotated_at     timestamptz,
  UNIQUE (tenant_id, target_kind, target_name)
);

CREATE TABLE gateway.consumed_tokens (
  jti           text PRIMARY KEY,         -- single use (ADR-0005)
  action_id     text NOT NULL,
  consumed_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE gateway.execution_journal (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  action_id     text NOT NULL,
  jti           text NOT NULL REFERENCES gateway.consumed_tokens(jti),
  started_at    timestamptz NOT NULL,
  finished_at   timestamptz,
  outcome       jsonb,
  reported_at   timestamptz               -- NULL until the control plane acknowledged the result
);
CREATE INDEX execution_journal_unreported_idx ON gateway.execution_journal (id) WHERE reported_at IS NULL;

-- ===================================================================== grants
REVOKE ALL ON SCHEMA reinly, gateway FROM PUBLIC;
GRANT USAGE ON SCHEMA reinly TO reinly_app, reinly_sealer, reinly_readonly, reinly_gateway;
GRANT USAGE ON SCHEMA gateway TO reinly_gateway;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA reinly TO reinly_app;
REVOKE UPDATE, DELETE, TRUNCATE ON reinly.audit_log, reinly.audit_checkpoints FROM reinly_app;
REVOKE UPDATE, DELETE, TRUNCATE ON reinly.action_status_transitions FROM reinly_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA reinly TO reinly_app;

GRANT SELECT ON reinly.audit_log TO reinly_sealer;
GRANT UPDATE (chain_index, prev_hash, hash, sealed_at) ON reinly.audit_log TO reinly_sealer;
GRANT SELECT, UPDATE ON reinly.audit_chain_heads TO reinly_sealer;
GRANT INSERT, SELECT ON reinly.audit_checkpoints TO reinly_sealer;

GRANT SELECT ON ALL TABLES IN SCHEMA reinly TO reinly_readonly;

-- Gateway: reads actions/tokens/kill switch/targets, writes executions; full use of gateway schema.
GRANT SELECT ON reinly.actions, reinly.execution_tokens, reinly.kill_switch_state, reinly.agents,
               reinly.targets, reinly.approvals TO reinly_gateway;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA gateway TO reinly_gateway;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA gateway TO reinly_gateway;
-- reinly_app has NO access to gateway.* (credentials stay out of reach of the control plane).

COMMIT;
