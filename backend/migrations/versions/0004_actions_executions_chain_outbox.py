"""Actions, executions, audit hash chain and the event outbox (Phase 5).

From docs/architecture/database/schema.sql:

* ``actions`` with the legal status transitions table and the guard trigger (5.1.7, 5.1.8);
* ``executions`` (5.2.4). The foreign key from ``token_jti`` to ``execution_tokens`` is added
  with the gateway (Phase 10); until then only agent-reported results (no token) exist;
* ``audit_chain_heads`` and ``audit_checkpoints`` for the hash chain (5.2.5);
* ``outbox_events`` for live events (5.2.12);
* monthly ``audit_log`` partitions from next month on (5.2.10). Rows of the current month
  stay in the default partition: a partition can't be created over rows already there.

``decisions`` needs the policy and risk configuration tables and comes with the decision
engine (Phase 8).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE_SQL = """
CREATE TYPE reinly.action_type AS ENUM (
  'file_read', 'file_write', 'file_modify', 'file_delete', 'terminal_exec',
  'db_query', 'db_write', 'api_call', 'git_commit', 'git_push', 'other');
CREATE TYPE reinly.action_status AS ENUM (
  'proposed', 'evaluating', 'pending_approval', 'approved', 'rejected',
  'blocked', 'executing', 'succeeded', 'failed', 'cancelled');
CREATE TYPE reinly.execution_status AS ENUM ('succeeded', 'failed', 'timeout', 'cancelled');
CREATE TYPE reinly.result_source    AS ENUM ('gateway', 'agent');

CREATE TABLE reinly.actions (
  id                        text NOT NULL,
  tenant_id                 text NOT NULL,
  agent_id                  text NOT NULL,
  type                      reinly.action_type NOT NULL,
  resource                  text NOT NULL,
  status                    reinly.action_status NOT NULL DEFAULT 'proposed',
  reason_code               text,
  enforcement_mode          reinly.enforcement_mode NOT NULL,
  action_hash               text NOT NULL,
  canonical_action          jsonb NOT NULL,
  context                   jsonb NOT NULL DEFAULT '{}',
  session_id                text,
  parent_action_id          text,
  delegation_chain          text[] NOT NULL DEFAULT '{}',
  idempotency_key           text,
  auto_execute_on_approval  boolean NOT NULL DEFAULT false,
  received_at               timestamptz NOT NULL DEFAULT now(),
  updated_at                timestamptz NOT NULL DEFAULT now(),
  completed_at              timestamptz,
  CONSTRAINT pk_actions PRIMARY KEY (id),
  CONSTRAINT ck_actions_id_format CHECK (id ~ '^act_[0-9A-HJKMNP-TV-Z]{26}$'),
  CONSTRAINT ck_actions_action_hash_format CHECK (action_hash ~ '^sha256:[0-9a-f]{64}$'),
  CONSTRAINT ck_actions_completed_when_final CHECK (
    (status IN ('rejected', 'blocked', 'succeeded', 'failed', 'cancelled'))
    = (completed_at IS NOT NULL)),
  CONSTRAINT fk_actions_tenant_id_tenants FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
  CONSTRAINT fk_actions_agent_id_agents FOREIGN KEY (agent_id) REFERENCES reinly.agents (id),
  CONSTRAINT fk_actions_parent_action_id_actions
    FOREIGN KEY (parent_action_id) REFERENCES reinly.actions (id)
);
CREATE UNIQUE INDEX uq_actions_agent_idempotency_key ON reinly.actions (agent_id, idempotency_key)
  WHERE idempotency_key IS NOT NULL;
CREATE INDEX ix_actions_tenant_received ON reinly.actions (tenant_id, received_at DESC);
CREATE INDEX ix_actions_agent_received  ON reinly.actions (agent_id, received_at DESC);
CREATE INDEX ix_actions_open ON reinly.actions (status, updated_at)
  WHERE status IN ('proposed', 'evaluating', 'pending_approval', 'approved', 'executing');
CREATE INDEX ix_actions_session ON reinly.actions (session_id) WHERE session_id IS NOT NULL;

CREATE TABLE reinly.action_status_transitions (
  from_status reinly.action_status NOT NULL,
  to_status   reinly.action_status NOT NULL,
  CONSTRAINT pk_action_status_transitions PRIMARY KEY (from_status, to_status)
);
INSERT INTO reinly.action_status_transitions (from_status, to_status) VALUES
  ('proposed', 'evaluating'), ('proposed', 'blocked'),
  ('evaluating', 'blocked'), ('evaluating', 'approved'), ('evaluating', 'pending_approval'),
  ('pending_approval', 'approved'), ('pending_approval', 'rejected'),
  ('pending_approval', 'cancelled'),
  ('approved', 'executing'), ('approved', 'cancelled'), ('approved', 'rejected'),
  ('executing', 'succeeded'), ('executing', 'failed'), ('executing', 'cancelled');

CREATE FUNCTION reinly.guard_action_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id OR NEW.agent_id <> OLD.agent_id
     OR NEW.type <> OLD.type OR NEW.action_hash <> OLD.action_hash
     OR NEW.canonical_action <> OLD.canonical_action OR NEW.received_at <> OLD.received_at THEN
    RAISE EXCEPTION 'immutable action fields cannot change (action %)', OLD.id
      USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.status <> OLD.status AND NOT EXISTS (
       SELECT 1 FROM reinly.action_status_transitions t
       WHERE t.from_status = OLD.status AND t.to_status = NEW.status) THEN
    RAISE EXCEPTION 'illegal action status transition % -> % (action %)',
      OLD.status, NEW.status, OLD.id USING ERRCODE = 'check_violation';
  END IF;
  NEW.updated_at := now();
  RETURN NEW;
END $$;
CREATE TRIGGER actions_guard BEFORE UPDATE ON reinly.actions
  FOR EACH ROW EXECUTE FUNCTION reinly.guard_action_update();

CREATE TABLE reinly.executions (
  id             text NOT NULL,
  tenant_id      text NOT NULL,
  action_id      text NOT NULL,
  token_jti      text,
  source         reinly.result_source NOT NULL,
  status         reinly.execution_status NOT NULL,
  started_at     timestamptz NOT NULL,
  finished_at    timestamptz NOT NULL,
  duration_ms    integer GENERATED ALWAYS AS (
                   (extract(epoch FROM (finished_at - started_at)) * 1000)::integer) STORED,
  exit_code      integer,
  http_status    smallint,
  rows_affected  bigint,
  result         jsonb NOT NULL DEFAULT '{}',
  error_code     text,
  CONSTRAINT pk_executions PRIMARY KEY (id),
  CONSTRAINT ck_executions_id_format CHECK (id ~ '^exe_[0-9A-HJKMNP-TV-Z]{26}$'),
  CONSTRAINT ck_executions_token_iff_gateway CHECK ((source = 'gateway') = (token_jti IS NOT NULL)),
  CONSTRAINT ck_executions_finished_after_start CHECK (finished_at >= started_at),
  CONSTRAINT uq_executions_action_id UNIQUE (action_id),
  CONSTRAINT fk_executions_tenant_id_tenants FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
  CONSTRAINT fk_executions_action_id_actions FOREIGN KEY (action_id) REFERENCES reinly.actions (id)
);

CREATE TABLE reinly.audit_chain_heads (
  tenant_id     text NOT NULL,
  last_index    bigint NOT NULL DEFAULT 0,
  last_hash     bytea NOT NULL
                DEFAULT '\\x0000000000000000000000000000000000000000000000000000000000000000',
  updated_at    timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_audit_chain_heads PRIMARY KEY (tenant_id),
  CONSTRAINT fk_audit_chain_heads_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id)
);

CREATE TABLE reinly.audit_checkpoints (
  tenant_id     text NOT NULL,
  chain_index   bigint NOT NULL,
  hash          bytea NOT NULL,
  key_id        text NOT NULL,
  signature     bytea NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  exported_to   text,
  CONSTRAINT pk_audit_checkpoints PRIMARY KEY (tenant_id, chain_index),
  CONSTRAINT fk_audit_checkpoints_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id)
);

CREATE TABLE reinly.outbox_events (
  id            bigint GENERATED ALWAYS AS IDENTITY,
  tenant_id     text NOT NULL,
  stream        text NOT NULL,
  event_type    text NOT NULL,
  payload       jsonb NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  published_at  timestamptz,
  CONSTRAINT pk_outbox_events PRIMARY KEY (id)
);
CREATE INDEX ix_outbox_events_unpublished ON reinly.outbox_events (id) WHERE published_at IS NULL;

CREATE FUNCTION reinly.ensure_audit_partitions(months_ahead integer) RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
  first_month date := (date_trunc('month', now()) + interval '1 month')::date;
  m date;
  created integer := 0;
  name text;
BEGIN
  FOR i IN 0 .. greatest(months_ahead, 1) - 1 LOOP
    m := (first_month + make_interval(months => i))::date;
    name := format('audit_log_%s', to_char(m, 'YYYY_MM'));
    IF to_regclass('reinly.' || name) IS NULL THEN
      EXECUTE format(
        'CREATE TABLE reinly.%I PARTITION OF reinly.audit_log FOR VALUES FROM (%L) TO (%L)',
        name, m, (m + interval '1 month')::date);
      created := created + 1;
    END IF;
  END LOOP;
  RETURN created;
END $$;
SELECT reinly.ensure_audit_partitions(3);
"""

DOWNGRADE_SQL = """
DROP FUNCTION reinly.ensure_audit_partitions(integer);
DROP TABLE reinly.outbox_events;
DROP TABLE reinly.audit_checkpoints;
DROP TABLE reinly.audit_chain_heads;
DROP TABLE reinly.executions;
DROP TRIGGER actions_guard ON reinly.actions;
DROP FUNCTION reinly.guard_action_update();
DROP TABLE reinly.action_status_transitions;
DROP TABLE reinly.actions;
DROP TYPE reinly.result_source;
DROP TYPE reinly.execution_status;
DROP TYPE reinly.action_status;
DROP TYPE reinly.action_type;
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
    # Monthly audit_log partitions created by ensure_audit_partitions belong to audit_log and
    # are dropped with it by migration 0003's downgrade.
    for statement in statements(DOWNGRADE_SQL):
        op.execute(statement)
