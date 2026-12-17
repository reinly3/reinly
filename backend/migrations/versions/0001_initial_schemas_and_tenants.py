"""Initial schemas and tenants table.

Creates the ``reinly`` (control plane) and ``gateway`` (data plane) schemas from
docs/architecture/database/schema.sql, and the first table, ``reinly.tenants``.
Later phases add their tables in their own migrations.

Database roles (reinly_app, reinly_sealer, reinly_gateway, reinly_readonly) are
cluster-level objects created by the deployment, not by migrations.

Revision ID: 0001
Revises:
Create Date: 2026-12-17
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS reinly")
    op.execute("CREATE SCHEMA IF NOT EXISTS gateway")
    op.create_table(
        "tenants",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("id ~ '^ten_[0-9A-HJKMNP-TV-Z]{26}$'", name="ck_tenants_id_format"),
        sa.PrimaryKeyConstraint("id", name="pk_tenants"),
        schema="reinly",
    )


def downgrade() -> None:
    op.drop_table("tenants", schema="reinly")
    op.execute("DROP SCHEMA IF EXISTS gateway")
    op.execute("DROP SCHEMA IF EXISTS reinly")
