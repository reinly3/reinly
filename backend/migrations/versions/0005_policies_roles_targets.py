"""Policies, roles, policy set versions, agent roles and the resource registry (Phase 6).

From docs/architecture/database/schema.sql: policy_documents, policy_document_versions,
policy_set_versions, agent_roles, targets and resource_labels, plus
tenants.current_policy_set_version_id. The risk configuration column comes with Phase 7.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE_SQL = """
CREATE TYPE reinly.policy_kind AS ENUM ('Policy', 'Role');
CREATE TYPE reinly.target_kind AS ENUM ('file', 'terminal', 'database', 'http', 'git', 'other');
CREATE TYPE reinly.sensitivity AS ENUM ('public', 'internal', 'confidential', 'restricted');
CREATE TYPE reinly.environment AS ENUM ('production', 'staging', 'dev');

CREATE TABLE reinly.targets (
  id             text NOT NULL,
  tenant_id      text NOT NULL,
  kind           reinly.target_kind NOT NULL,
  name           text NOT NULL,
  sensitivity    reinly.sensitivity NOT NULL DEFAULT 'internal',
  environment    reinly.environment,
  config         jsonb NOT NULL DEFAULT '{}',
  executor_ready boolean NOT NULL DEFAULT false,
  created_at     timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_targets PRIMARY KEY (id),
  CONSTRAINT ck_targets_id_format CHECK (id ~ '^tgt_[0-9A-HJKMNP-TV-Z]{26}$'),
  CONSTRAINT uq_targets_tenant_id_kind_name UNIQUE (tenant_id, kind, name),
  CONSTRAINT fk_targets_tenant_id_tenants FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id)
);

CREATE TABLE reinly.resource_labels (
  id           text NOT NULL,
  tenant_id    text NOT NULL,
  pattern      text NOT NULL,
  sensitivity  reinly.sensitivity,
  environment  reinly.environment,
  priority     integer NOT NULL DEFAULT 100,
  description  text,
  CONSTRAINT pk_resource_labels PRIMARY KEY (id),
  CONSTRAINT ck_resource_labels_id_format CHECK (id ~ '^rsl_[0-9A-HJKMNP-TV-Z]{26}$'),
  CONSTRAINT uq_resource_labels_tenant_id_pattern UNIQUE (tenant_id, pattern),
  CONSTRAINT fk_resource_labels_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id)
);

CREATE TABLE reinly.policy_documents (
  id          text NOT NULL,
  tenant_id   text NOT NULL,
  kind        reinly.policy_kind NOT NULL,
  name        text NOT NULL,
  deleted_at  timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_policy_documents PRIMARY KEY (id),
  CONSTRAINT ck_policy_documents_id_format CHECK (id ~ '^pol_[0-9A-HJKMNP-TV-Z]{26}$'),
  CONSTRAINT uq_policy_documents_tenant_id_kind_name UNIQUE (tenant_id, kind, name),
  CONSTRAINT fk_policy_documents_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id)
);

CREATE TABLE reinly.policy_document_versions (
  id           text NOT NULL,
  document_id  text NOT NULL,
  version      integer NOT NULL,
  content      jsonb NOT NULL,
  source_yaml  text,
  change_note  text,
  created_by   text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_policy_document_versions PRIMARY KEY (id),
  CONSTRAINT ck_policy_document_versions_id_format CHECK (id ~ '^pdv_[0-9A-HJKMNP-TV-Z]{26}$'),
  CONSTRAINT ck_policy_document_versions_version_positive CHECK (version > 0),
  CONSTRAINT uq_policy_document_versions_document_id_version UNIQUE (document_id, version),
  CONSTRAINT fk_policy_document_versions_document_id_policy_documents
    FOREIGN KEY (document_id) REFERENCES reinly.policy_documents (id),
  CONSTRAINT fk_policy_document_versions_created_by_users
    FOREIGN KEY (created_by) REFERENCES reinly.users (id)
);

CREATE TABLE reinly.policy_set_versions (
  id                    text NOT NULL,
  tenant_id             text NOT NULL,
  version               integer NOT NULL,
  document_version_ids  text[] NOT NULL,
  created_by            text,
  created_at            timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_policy_set_versions PRIMARY KEY (id),
  CONSTRAINT ck_policy_set_versions_id_format CHECK (id ~ '^psv_[0-9A-HJKMNP-TV-Z]{26}$'),
  CONSTRAINT ck_policy_set_versions_version_positive CHECK (version > 0),
  CONSTRAINT uq_policy_set_versions_tenant_id_version UNIQUE (tenant_id, version),
  CONSTRAINT fk_policy_set_versions_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
  CONSTRAINT fk_policy_set_versions_created_by_users
    FOREIGN KEY (created_by) REFERENCES reinly.users (id)
);

CREATE TABLE reinly.agent_roles (
  agent_id          text NOT NULL,
  role_document_id  text NOT NULL,
  granted_by        text,
  granted_at        timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_agent_roles PRIMARY KEY (agent_id, role_document_id),
  CONSTRAINT fk_agent_roles_agent_id_agents
    FOREIGN KEY (agent_id) REFERENCES reinly.agents (id) ON DELETE CASCADE,
  CONSTRAINT fk_agent_roles_role_document_id_policy_documents
    FOREIGN KEY (role_document_id) REFERENCES reinly.policy_documents (id),
  CONSTRAINT fk_agent_roles_granted_by_users FOREIGN KEY (granted_by) REFERENCES reinly.users (id)
);

ALTER TABLE reinly.tenants ADD COLUMN current_policy_set_version_id text;
ALTER TABLE reinly.tenants
  ADD CONSTRAINT fk_tenants_current_policy_set_version_id_policy_set_versions
  FOREIGN KEY (current_policy_set_version_id) REFERENCES reinly.policy_set_versions (id);
"""

DOWNGRADE_SQL = """
ALTER TABLE reinly.tenants
  DROP CONSTRAINT fk_tenants_current_policy_set_version_id_policy_set_versions;
ALTER TABLE reinly.tenants DROP COLUMN current_policy_set_version_id;
DROP TABLE reinly.agent_roles;
DROP TABLE reinly.policy_set_versions;
DROP TABLE reinly.policy_document_versions;
DROP TABLE reinly.policy_documents;
DROP TABLE reinly.resource_labels;
DROP TABLE reinly.targets;
DROP TYPE reinly.environment;
DROP TYPE reinly.sensitivity;
DROP TYPE reinly.target_kind;
DROP TYPE reinly.policy_kind;
"""


def statements(sql: str) -> list[str]:
    """Split a script into statements (asyncpg runs one statement per call)."""
    result: list[str] = []
    buffer: list[str] = []
    for line in sql.splitlines():
        buffer.append(line)
        if line.rstrip().endswith(";"):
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
