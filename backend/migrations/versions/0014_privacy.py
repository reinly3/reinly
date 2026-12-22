"""Data retention, deletion and privacy controls (task 18.7).

* ``actions.parameters_purged_at``: when the action's parameters, context and execution
  result were removed by retention (docs/operations/privacy.md).
* ``guard_action_update``: the canonical payload stays immutable, with one exception: a
  **finished** action's ``parameters`` may be replaced, once, by ``{"_purged": true}``,
  together with setting ``parameters_purged_at``. Nothing else in the payload, and nothing
  in an unfinished action, can change. The action hash is kept, so approvals and audit
  entries still identify exactly what was decided.
* ``users.erased_at``: when a user's personal data was erased.
* ``ix_actions_agent_pending``: the per-agent pending-approval count behind the quota
  (task 18.14) reads only the agent's waiting actions.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GUARD_WITH_PURGE = """
CREATE OR REPLACE FUNCTION reinly.guard_action_update() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  purge boolean := OLD.completed_at IS NOT NULL
    AND OLD.parameters_purged_at IS NULL
    AND NEW.parameters_purged_at IS NOT NULL
    AND NEW.canonical_action = jsonb_set(OLD.canonical_action, '{parameters}',
                                         '{"_purged": true}'::jsonb);
BEGIN
  IF NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id OR NEW.agent_id <> OLD.agent_id
     OR NEW.type <> OLD.type OR NEW.action_hash <> OLD.action_hash
     OR (NEW.canonical_action <> OLD.canonical_action AND NOT purge)
     OR NEW.received_at <> OLD.received_at
     OR (OLD.parameters_purged_at IS NOT NULL
         AND NEW.parameters_purged_at IS DISTINCT FROM OLD.parameters_purged_at)
     OR (NEW.parameters_purged_at IS NOT NULL AND OLD.parameters_purged_at IS NULL
         AND NOT purge) THEN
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
END $$
"""

GUARD_ORIGINAL = """
CREATE OR REPLACE FUNCTION reinly.guard_action_update() RETURNS trigger LANGUAGE plpgsql AS $$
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
END $$
"""

UPGRADE = [
    "ALTER TABLE reinly.actions ADD COLUMN parameters_purged_at timestamptz",
    "CREATE INDEX ix_actions_retention ON reinly.actions (completed_at) "
    "WHERE completed_at IS NOT NULL AND parameters_purged_at IS NULL",
    GUARD_WITH_PURGE,
    "ALTER TABLE reinly.users ADD COLUMN erased_at timestamptz",
    "CREATE INDEX ix_actions_agent_pending ON reinly.actions (agent_id) "
    "WHERE status = 'pending_approval'",
]

DOWNGRADE = [
    "DROP INDEX reinly.ix_actions_agent_pending",
    "ALTER TABLE reinly.users DROP COLUMN erased_at",
    GUARD_ORIGINAL,
    "DROP INDEX reinly.ix_actions_retention",
    "ALTER TABLE reinly.actions DROP COLUMN parameters_purged_at",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
