"""Fix the name of the tenants ID check constraint.

Migration 0001 passed the full name "ck_tenants_id_format" to a check constraint, and the
naming convention prefixed it again, giving "ck_tenants_ck_tenants_id_format". 0001 is
already on main, so it is fixed forward here instead of being edited.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-17
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


OLD_NAME = "ck_tenants_ck_tenants_id_format"
NEW_NAME = "ck_tenants_id_format"


def upgrade() -> None:
    op.execute(f"ALTER TABLE reinly.tenants RENAME CONSTRAINT {OLD_NAME} TO {NEW_NAME}")


def downgrade() -> None:
    op.execute(f"ALTER TABLE reinly.tenants RENAME CONSTRAINT {NEW_NAME} TO {OLD_NAME}")
