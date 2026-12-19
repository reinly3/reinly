"""Risk configuration versions (Phase 7).

From docs/architecture/database/schema.sql: risk_config_versions and
tenants.current_risk_config_version_id.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-19
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE reinly.risk_config_versions (
      id          text NOT NULL,
      tenant_id   text NOT NULL,
      version     integer NOT NULL,
      content     jsonb NOT NULL,
      change_note text,
      created_by  text,
      created_at  timestamptz NOT NULL DEFAULT now(),
      CONSTRAINT pk_risk_config_versions PRIMARY KEY (id),
      CONSTRAINT ck_risk_config_versions_id_format CHECK (id ~ '^rcv_[0-9A-HJKMNP-TV-Z]{26}$'),
      CONSTRAINT ck_risk_config_versions_version_positive CHECK (version > 0),
      CONSTRAINT uq_risk_config_versions_tenant_id_version UNIQUE (tenant_id, version),
      CONSTRAINT fk_risk_config_versions_tenant_id_tenants
        FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
      CONSTRAINT fk_risk_config_versions_created_by_users
        FOREIGN KEY (created_by) REFERENCES reinly.users (id)
    )
    """,
    "ALTER TABLE reinly.tenants ADD COLUMN current_risk_config_version_id text",
    """
    ALTER TABLE reinly.tenants
      ADD CONSTRAINT fk_tenants_current_risk_config_version_id_risk_config_versions
      FOREIGN KEY (current_risk_config_version_id) REFERENCES reinly.risk_config_versions (id)
    """,
]

DOWNGRADE = [
    """
    ALTER TABLE reinly.tenants
      DROP CONSTRAINT fk_tenants_current_risk_config_version_id_risk_config_versions
    """,
    "ALTER TABLE reinly.tenants DROP COLUMN current_risk_config_version_id",
    "DROP TABLE reinly.risk_config_versions",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
