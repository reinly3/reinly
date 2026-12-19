"""Execution tokens and the gateway's own tables (Phase 10).

From docs/architecture/database/schema.sql: reinly.execution_tokens, gateway.credentials,
gateway.consumed_tokens and gateway.execution_journal. The control plane must have no
access to gateway.* in a real deployment (database roles, 10.3.2); the gateway reads a few
reinly.* tables.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-19
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE reinly.execution_tokens (
      jti         text NOT NULL,
      tenant_id   text NOT NULL,
      action_id   text NOT NULL,
      decision_id text NOT NULL,
      approval_id text,
      key_id      text NOT NULL,
      issued_at   timestamptz NOT NULL DEFAULT now(),
      expires_at  timestamptz NOT NULL,
      revoked_at  timestamptz,
      CONSTRAINT pk_execution_tokens PRIMARY KEY (jti),
      CONSTRAINT fk_execution_tokens_tenant_id_tenants
        FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
      CONSTRAINT fk_execution_tokens_action_id_actions
        FOREIGN KEY (action_id) REFERENCES reinly.actions (id),
      CONSTRAINT fk_execution_tokens_decision_id_decisions
        FOREIGN KEY (decision_id) REFERENCES reinly.decisions (id),
      CONSTRAINT fk_execution_tokens_approval_id_approvals
        FOREIGN KEY (approval_id) REFERENCES reinly.approvals (id)
    )
    """,
    "CREATE INDEX ix_execution_tokens_action_id ON reinly.execution_tokens (action_id)",
    """
    CREATE TABLE gateway.credentials (
      id          text NOT NULL,
      tenant_id   text NOT NULL,
      target_kind text NOT NULL,
      target_name text NOT NULL,
      ciphertext  bytea NOT NULL,
      dek_wrapped bytea NOT NULL,
      kek_id      text NOT NULL,
      created_at  timestamptz NOT NULL DEFAULT now(),
      rotated_at  timestamptz,
      CONSTRAINT pk_credentials PRIMARY KEY (id),
      CONSTRAINT ck_credentials_id_format CHECK (id ~ '^crd_[0-9A-HJKMNP-TV-Z]{26}$'),
      CONSTRAINT uq_credentials_tenant_id_target_kind_target_name
        UNIQUE (tenant_id, target_kind, target_name)
    )
    """,
    """
    CREATE TABLE gateway.consumed_tokens (
      jti         text NOT NULL,
      action_id   text NOT NULL,
      consumed_at timestamptz NOT NULL DEFAULT now(),
      CONSTRAINT pk_consumed_tokens PRIMARY KEY (jti)
    )
    """,
    """
    CREATE TABLE gateway.execution_journal (
      id          bigint GENERATED ALWAYS AS IDENTITY,
      action_id   text NOT NULL,
      jti         text NOT NULL,
      started_at  timestamptz NOT NULL,
      finished_at timestamptz,
      outcome     jsonb,
      reported_at timestamptz,
      CONSTRAINT pk_execution_journal PRIMARY KEY (id),
      CONSTRAINT fk_execution_journal_jti_consumed_tokens
        FOREIGN KEY (jti) REFERENCES gateway.consumed_tokens (jti)
    )
    """,
    "CREATE INDEX ix_execution_journal_unreported ON gateway.execution_journal (id) "
    "WHERE reported_at IS NULL",
]

DOWNGRADE = [
    "DROP TABLE gateway.execution_journal",
    "DROP TABLE gateway.consumed_tokens",
    "DROP TABLE gateway.credentials",
    "DROP TABLE reinly.execution_tokens",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
