"""Kill switch history (Phase 11).

From docs/architecture/database/schema.sql: reinly.kill_switch_state. The current state is
the latest row per (tenant, agent); agent_id NULL is the tenant's global switch. History
is kept. Per-agent suspension itself lives in agents.status (authoritative, re-read on
every request); these rows are its history and the global switch's only record.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-20
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE reinly.kill_switch_state (
      id         bigint GENERATED ALWAYS AS IDENTITY,
      tenant_id  text NOT NULL,
      agent_id   text,
      engaged    boolean NOT NULL,
      reason     text NOT NULL,
      changed_by text NOT NULL,
      changed_at timestamptz NOT NULL DEFAULT now(),
      CONSTRAINT pk_kill_switch_state PRIMARY KEY (id),
      CONSTRAINT fk_kill_switch_state_tenant_id_tenants
        FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
      CONSTRAINT fk_kill_switch_state_agent_id_agents
        FOREIGN KEY (agent_id) REFERENCES reinly.agents (id),
      CONSTRAINT fk_kill_switch_state_changed_by_users
        FOREIGN KEY (changed_by) REFERENCES reinly.users (id)
    )
    """,
    "CREATE INDEX kill_switch_latest_idx ON reinly.kill_switch_state "
    "(tenant_id, agent_id, changed_at DESC)",
]

DOWNGRADE = ["DROP TABLE reinly.kill_switch_state"]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
