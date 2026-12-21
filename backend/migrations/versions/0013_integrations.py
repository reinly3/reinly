"""Integrations (Phase 17): SSO identities, Slack approval messages, SIEM export cursors.

* ``users.oidc_issuer`` / ``users.oidc_subject``: the IdP identity a user signs in with
  (docs/architecture/13-sso-oidc.md). Unique together; both set or both NULL.
* ``slack_messages``: the Slack message posted for each approval, so it is posted once and
  updated once decided.
* ``export_cursors``: how far each SIEM destination has read the audit log.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-21
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "ALTER TABLE reinly.users ADD COLUMN oidc_issuer text, ADD COLUMN oidc_subject text",
    "ALTER TABLE reinly.users ADD CONSTRAINT uq_users_oidc_issuer_oidc_subject "
    "UNIQUE (oidc_issuer, oidc_subject)",
    "ALTER TABLE reinly.users ADD CONSTRAINT ck_users_oidc_identity_complete "
    "CHECK ((oidc_issuer IS NULL) = (oidc_subject IS NULL))",
    """
    CREATE TABLE reinly.slack_messages (
      approval_id text NOT NULL,
      tenant_id   text NOT NULL,
      channel     text NOT NULL,
      ts          text NOT NULL,
      posted_at   timestamptz NOT NULL DEFAULT now(),
      closed_at   timestamptz,
      CONSTRAINT pk_slack_messages PRIMARY KEY (approval_id),
      CONSTRAINT fk_slack_messages_approval_id_approvals
        FOREIGN KEY (approval_id) REFERENCES reinly.approvals (id),
      CONSTRAINT fk_slack_messages_tenant_id_tenants
        FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id)
    )
    """,
    "CREATE INDEX ix_slack_messages_open ON reinly.slack_messages (posted_at) "
    "WHERE closed_at IS NULL",
    """
    CREATE TABLE reinly.export_cursors (
      name        text NOT NULL,
      last_id     bigint NOT NULL DEFAULT 0,
      exported    bigint NOT NULL DEFAULT 0,
      updated_at  timestamptz NOT NULL DEFAULT now(),
      last_error  text,
      CONSTRAINT pk_export_cursors PRIMARY KEY (name)
    )
    """,
]

DOWNGRADE = [
    "DROP TABLE reinly.export_cursors",
    "DROP TABLE reinly.slack_messages",
    "ALTER TABLE reinly.users DROP CONSTRAINT ck_users_oidc_identity_complete",
    "ALTER TABLE reinly.users DROP CONSTRAINT uq_users_oidc_issuer_oidc_subject",
    "ALTER TABLE reinly.users DROP COLUMN oidc_subject, DROP COLUMN oidc_issuer",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
