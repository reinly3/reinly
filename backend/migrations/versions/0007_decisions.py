"""Decisions (Phase 8).

From docs/architecture/database/schema.sql: decision_outcome and reinly.decisions.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-19
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "CREATE TYPE reinly.decision_outcome AS ENUM "
    "('allow', 'require_approval', 'require_flagged_approval', 'deny')",
    """
    CREATE TABLE reinly.decisions (
      id                     text NOT NULL,
      tenant_id              text NOT NULL,
      action_id              text NOT NULL,
      outcome                reinly.decision_outcome NOT NULL,
      category               reinly.risk_category NOT NULL,
      risk_score             smallint NOT NULL,
      reason_code            text,
      risk_explanation       jsonb NOT NULL,
      matched_rules          jsonb NOT NULL,
      policy_set_version_id  text NOT NULL,
      risk_config_version_id text NOT NULL,
      evaluation_ms          real NOT NULL,
      decided_at             timestamptz NOT NULL DEFAULT now(),
      CONSTRAINT pk_decisions PRIMARY KEY (id),
      CONSTRAINT ck_decisions_id_format CHECK (id ~ '^dec_[0-9A-HJKMNP-TV-Z]{26}$'),
      CONSTRAINT ck_decisions_risk_score_range CHECK (risk_score BETWEEN 0 AND 100),
      CONSTRAINT ck_decisions_deny_is_prohibited CHECK (
        (outcome = 'deny') = (category = 'PROHIBITED')
        OR (outcome = 'deny' AND coalesce(reason_code, '') = 'GATEWAY_MODE_REQUIRED')
      ),
      CONSTRAINT uq_decisions_action_id UNIQUE (action_id),
      CONSTRAINT fk_decisions_tenant_id_tenants
        FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
      CONSTRAINT fk_decisions_action_id_actions
        FOREIGN KEY (action_id) REFERENCES reinly.actions (id),
      CONSTRAINT fk_decisions_policy_set_version_id_policy_set_versions
        FOREIGN KEY (policy_set_version_id) REFERENCES reinly.policy_set_versions (id),
      CONSTRAINT fk_decisions_risk_config_version_id_risk_config_versions
        FOREIGN KEY (risk_config_version_id) REFERENCES reinly.risk_config_versions (id)
    )
    """,
    "CREATE INDEX ix_decisions_tenant_category ON reinly.decisions "
    "(tenant_id, category, decided_at DESC)",
]

DOWNGRADE = [
    "DROP TABLE reinly.decisions",
    "DROP TYPE reinly.decision_outcome",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
