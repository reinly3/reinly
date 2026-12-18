"""Users, sessions, agents, API keys and the audit log (Phase 4).

Tables from docs/architecture/database/schema.sql: users, user_sessions, agents,
agent_credentials and audit_log (append-only, partitioned by month, with the guard
triggers; the sealer that fills chain_index/prev_hash/hash comes with Phase 5).

Constraint names follow the ORM naming convention (core.db.NAMING_CONVENTION);
tests/integration/test_migrations.py checks that they match the models.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ULID = "[0-9A-HJKMNP-TV-Z]{26}"

UPGRADE_SQL = f"""
CREATE TYPE reinly.agent_status     AS ENUM ('active', 'suspended', 'deactivated');
CREATE TYPE reinly.enforcement_mode AS ENUM ('gateway', 'advisory');
CREATE TYPE reinly.risk_category    AS ENUM ('LOW', 'MEDIUM', 'HIGH', 'PROHIBITED');
CREATE TYPE reinly.user_role        AS ENUM ('superadmin', 'approver', 'auditor');
CREATE TYPE reinly.user_status      AS ENUM ('active', 'disabled');
CREATE TYPE reinly.actor_type       AS ENUM ('agent', 'user', 'system');

CREATE TABLE reinly.users (
  id                  text NOT NULL,
  tenant_id           text NOT NULL,
  email               text NOT NULL,
  display_name        text NOT NULL,
  password_hash       text,
  role                reinly.user_role NOT NULL,
  status              reinly.user_status NOT NULL DEFAULT 'active',
  failed_login_count  integer NOT NULL DEFAULT 0,
  locked_until        timestamptz,
  created_at          timestamptz NOT NULL DEFAULT now(),
  last_login_at       timestamptz,
  CONSTRAINT pk_users PRIMARY KEY (id),
  CONSTRAINT ck_users_id_format CHECK (id ~ '^usr_{ULID}$'),
  CONSTRAINT ck_users_email_lowercase CHECK (email = lower(email)),
  CONSTRAINT uq_users_tenant_id_email UNIQUE (tenant_id, email),
  CONSTRAINT fk_users_tenant_id_tenants FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id)
);

CREATE TABLE reinly.user_sessions (
  id                  text NOT NULL,
  user_id             text NOT NULL,
  refresh_token_hash  bytea NOT NULL,
  created_at          timestamptz NOT NULL DEFAULT now(),
  expires_at          timestamptz NOT NULL,
  revoked_at          timestamptz,
  user_agent          text,
  ip                  inet,
  CONSTRAINT pk_user_sessions PRIMARY KEY (id),
  CONSTRAINT ck_user_sessions_id_format CHECK (id ~ '^ses_{ULID}$'),
  CONSTRAINT uq_user_sessions_refresh_token_hash UNIQUE (refresh_token_hash),
  CONSTRAINT fk_user_sessions_user_id_users FOREIGN KEY (user_id) REFERENCES reinly.users (id)
);
CREATE INDEX ix_user_sessions_user_id_active ON reinly.user_sessions (user_id)
  WHERE revoked_at IS NULL;

CREATE TABLE reinly.agents (
  id                     text NOT NULL,
  tenant_id              text NOT NULL,
  name                   text NOT NULL,
  description            text,
  owner_user_id          text NOT NULL,
  parent_id              text,
  root_id                text NOT NULL,
  depth                  smallint NOT NULL DEFAULT 0,
  status                 reinly.agent_status NOT NULL DEFAULT 'active',
  status_reason          text,
  status_changed_by      text,
  status_changed_at      timestamptz,
  enforcement_mode       reinly.enforcement_mode NOT NULL DEFAULT 'gateway',
  max_advisory_category  reinly.risk_category NOT NULL DEFAULT 'MEDIUM',
  framework              text,
  framework_version      text,
  tags                   text[] NOT NULL DEFAULT '{{}}',
  metadata               jsonb NOT NULL DEFAULT '{{}}',
  created_by             text,
  created_at             timestamptz NOT NULL DEFAULT now(),
  updated_at             timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_agents PRIMARY KEY (id),
  CONSTRAINT ck_agents_id_format CHECK (id ~ '^agt_{ULID}$'),
  CONSTRAINT ck_agents_depth_range CHECK (depth BETWEEN 0 AND 2),
  CONSTRAINT ck_agents_max_advisory_category
    CHECK (max_advisory_category IN ('LOW', 'MEDIUM', 'HIGH')),
  CONSTRAINT ck_agents_tree_shape CHECK (
    (parent_id IS NULL AND depth = 0 AND root_id = id) OR (parent_id IS NOT NULL AND depth > 0)),
  CONSTRAINT uq_agents_tenant_id_name UNIQUE (tenant_id, name),
  CONSTRAINT fk_agents_tenant_id_tenants FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
  CONSTRAINT fk_agents_owner_user_id_users FOREIGN KEY (owner_user_id) REFERENCES reinly.users (id),
  CONSTRAINT fk_agents_parent_id_agents FOREIGN KEY (parent_id) REFERENCES reinly.agents (id),
  CONSTRAINT fk_agents_root_id_agents FOREIGN KEY (root_id) REFERENCES reinly.agents (id),
  CONSTRAINT fk_agents_status_changed_by_users
    FOREIGN KEY (status_changed_by) REFERENCES reinly.users (id),
  CONSTRAINT fk_agents_created_by_users FOREIGN KEY (created_by) REFERENCES reinly.users (id)
);
CREATE INDEX ix_agents_root_id   ON reinly.agents (root_id);
CREATE INDEX ix_agents_parent_id ON reinly.agents (parent_id);

CREATE TABLE reinly.agent_credentials (
  id            text NOT NULL,
  tenant_id     text NOT NULL,
  agent_id      text NOT NULL,
  key_prefix    text NOT NULL,
  key_hash      bytea NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  expires_at    timestamptz,
  revoked_at    timestamptz,
  last_used_at  timestamptz,
  CONSTRAINT pk_agent_credentials PRIMARY KEY (id),
  CONSTRAINT ck_agent_credentials_id_format CHECK (id ~ '^key_{ULID}$'),
  CONSTRAINT uq_agent_credentials_key_prefix UNIQUE (key_prefix),
  CONSTRAINT fk_agent_credentials_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
  CONSTRAINT fk_agent_credentials_agent_id_agents
    FOREIGN KEY (agent_id) REFERENCES reinly.agents (id)
);
CREATE INDEX ix_agent_credentials_agent_id_active ON reinly.agent_credentials (agent_id)
  WHERE revoked_at IS NULL;

CREATE TABLE reinly.audit_log (
  id            bigint GENERATED ALWAYS AS IDENTITY,
  tenant_id     text NOT NULL,
  occurred_at   timestamptz NOT NULL DEFAULT now(),
  event_type    text NOT NULL,
  actor_type    reinly.actor_type NOT NULL,
  actor_id      text NOT NULL,
  subject_type  text NOT NULL,
  subject_id    text NOT NULL,
  request_id    text,
  data          jsonb NOT NULL DEFAULT '{{}}',
  chain_index   bigint,
  prev_hash     bytea,
  hash          bytea,
  sealed_at     timestamptz,
  CONSTRAINT pk_audit_log PRIMARY KEY (id, occurred_at),
  CONSTRAINT ck_audit_log_sealed_together CHECK (
    (chain_index IS NULL) = (hash IS NULL) AND (hash IS NULL) = (sealed_at IS NULL))
) PARTITION BY RANGE (occurred_at);
-- Rows land in the default partition until the maintenance job (Phase 5) creates monthly ones.
CREATE TABLE reinly.audit_log_default PARTITION OF reinly.audit_log DEFAULT;
CREATE INDEX ix_audit_log_unsealed ON reinly.audit_log (tenant_id, id) WHERE hash IS NULL;
CREATE INDEX ix_audit_log_chain    ON reinly.audit_log (tenant_id, chain_index);
CREATE INDEX ix_audit_log_subject  ON reinly.audit_log (subject_type, subject_id, occurred_at DESC);

CREATE FUNCTION reinly.audit_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
    RAISE EXCEPTION 'audit_log is append-only (% refused)', TG_OP
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  -- UPDATE: only the one-time sealing of an unsealed row is allowed.
  IF OLD.hash IS NOT NULL THEN
    RAISE EXCEPTION 'audit_log row % is sealed and immutable', OLD.id
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id OR NEW.occurred_at <> OLD.occurred_at
     OR NEW.event_type <> OLD.event_type OR NEW.actor_type <> OLD.actor_type
     OR NEW.actor_id <> OLD.actor_id OR NEW.subject_type <> OLD.subject_type
     OR NEW.subject_id <> OLD.subject_id OR NEW.request_id IS DISTINCT FROM OLD.request_id
     OR NEW.data <> OLD.data OR NEW.hash IS NULL THEN
    RAISE EXCEPTION 'audit_log row % may only be sealed, not modified', OLD.id
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER audit_log_no_update BEFORE UPDATE OR DELETE ON reinly.audit_log
  FOR EACH ROW EXECUTE FUNCTION reinly.audit_guard();
CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON reinly.audit_log
  FOR EACH STATEMENT EXECUTE FUNCTION reinly.audit_guard();
"""

DOWNGRADE_SQL = """
DROP TABLE reinly.audit_log;
DROP FUNCTION reinly.audit_guard();
DROP TABLE reinly.agent_credentials;
DROP TABLE reinly.agents;
DROP TABLE reinly.user_sessions;
DROP TABLE reinly.users;
DROP TYPE reinly.actor_type;
DROP TYPE reinly.user_status;
DROP TYPE reinly.user_role;
DROP TYPE reinly.risk_category;
DROP TYPE reinly.enforcement_mode;
DROP TYPE reinly.agent_status;
"""


def statements(sql: str) -> list[str]:
    """Split a script into statements (asyncpg runs one statement per call).

    Splits after lines ending in ``;``, except inside ``$$ ... $$`` function bodies.
    """
    result: list[str] = []
    buffer: list[str] = []
    in_body = False
    for line in sql.splitlines():
        if line.count("$$") % 2 == 1:
            in_body = not in_body
        buffer.append(line)
        if not in_body and line.rstrip().endswith(";"):
            statement = "\n".join(buffer).strip()
            if statement:
                result.append(statement)
            buffer = []
    if "\n".join(buffer).strip():
        raise ValueError("unterminated SQL statement")
    return result


def upgrade() -> None:
    for statement in statements(UPGRADE_SQL):
        op.execute(statement)


def downgrade() -> None:
    for statement in statements(DOWNGRADE_SQL):
        op.execute(statement)
