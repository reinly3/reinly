"""Approvals and approval votes (Phase 9).

From docs/architecture/database/schema.sql: approval_status, approval_vote,
reinly.approvals and reinly.approval_decisions.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-19
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "CREATE TYPE reinly.approval_status AS ENUM "
    "('pending', 'approved', 'rejected', 'expired', 'cancelled', 'consumed')",
    "CREATE TYPE reinly.approval_vote AS ENUM ('approve', 'reject')",
    """
    CREATE TABLE reinly.approvals (
      id                    text NOT NULL,
      tenant_id             text NOT NULL,
      action_id             text NOT NULL,
      decision_id           text NOT NULL,
      action_hash           text NOT NULL,
      nonce                 bytea NOT NULL,
      status                reinly.approval_status NOT NULL DEFAULT 'pending',
      flagged               boolean NOT NULL DEFAULT false,
      required_approvals    smallint NOT NULL DEFAULT 1,
      forbid_owner_approval boolean NOT NULL DEFAULT false,
      outside_agent_roles   boolean NOT NULL DEFAULT false,
      created_at            timestamptz NOT NULL DEFAULT now(),
      expires_at            timestamptz NOT NULL,
      decided_at            timestamptz,
      consumed_at           timestamptz,
      final_reason          text,
      CONSTRAINT pk_approvals PRIMARY KEY (id),
      CONSTRAINT ck_approvals_id_format CHECK (id ~ '^apr_[0-9A-HJKMNP-TV-Z]{26}$'),
      CONSTRAINT ck_approvals_action_hash_format CHECK (action_hash ~ '^sha256:[0-9a-f]{64}$'),
      CONSTRAINT ck_approvals_nonce_length CHECK (length(nonce) = 16),
      CONSTRAINT ck_approvals_required_approvals_range CHECK (required_approvals BETWEEN 1 AND 3),
      CONSTRAINT ck_approvals_expiry_after_creation CHECK (expires_at > created_at),
      CONSTRAINT uq_approvals_action_id UNIQUE (action_id),
      CONSTRAINT fk_approvals_tenant_id_tenants
        FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
      CONSTRAINT fk_approvals_action_id_actions
        FOREIGN KEY (action_id) REFERENCES reinly.actions (id),
      CONSTRAINT fk_approvals_decision_id_decisions
        FOREIGN KEY (decision_id) REFERENCES reinly.decisions (id)
    )
    """,
    "CREATE INDEX ix_approvals_pending ON reinly.approvals (tenant_id, expires_at) "
    "WHERE status = 'pending'",
    """
    CREATE TABLE reinly.approval_decisions (
      id              text NOT NULL,
      approval_id     text NOT NULL,
      user_id         text NOT NULL,
      vote            reinly.approval_vote NOT NULL,
      reason          text,
      confirmation_ok boolean NOT NULL DEFAULT false,
      decided_at      timestamptz NOT NULL DEFAULT now(),
      CONSTRAINT pk_approval_decisions PRIMARY KEY (id),
      CONSTRAINT ck_approval_decisions_id_format CHECK (id ~ '^apd_[0-9A-HJKMNP-TV-Z]{26}$'),
      CONSTRAINT uq_approval_decisions_approval_id_user_id UNIQUE (approval_id, user_id),
      CONSTRAINT fk_approval_decisions_approval_id_approvals
        FOREIGN KEY (approval_id) REFERENCES reinly.approvals (id),
      CONSTRAINT fk_approval_decisions_user_id_users
        FOREIGN KEY (user_id) REFERENCES reinly.users (id)
    )
    """,
]

DOWNGRADE = [
    "DROP TABLE reinly.approval_decisions",
    "DROP TABLE reinly.approvals",
    "DROP TYPE reinly.approval_vote",
    "DROP TYPE reinly.approval_status",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
