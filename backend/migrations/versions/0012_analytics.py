"""Analytics (Phase 16): daily risk rollup, alert rules, alert events, weekly report runs.

* ``analytics_risk_daily`` is a materialized view of decisions per tenant, agent, UTC day and
  category, refreshed concurrently by a background worker (docs/architecture/23-analytics.md).
  ``analytics_refresh`` records when each view was last refreshed, so the API can say how
  fresh its numbers are.
* ``alert_rules`` / ``alert_events``: threshold rules evaluated by a worker; each firing is a row
  that the notifier sends once.
* ``report_runs``: one row per tenant and ISO week once the weekly summary was sent.
* Two indexes for time-range analytics on decisions and approvals.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-21
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    "CREATE INDEX ix_decisions_tenant_id_decided_at ON reinly.decisions (tenant_id, decided_at)",
    "CREATE INDEX ix_approvals_tenant_id_created_at ON reinly.approvals (tenant_id, created_at)",
    """
    CREATE MATERIALIZED VIEW reinly.analytics_risk_daily AS
    SELECT d.tenant_id,
           a.agent_id,
           (d.decided_at AT TIME ZONE 'UTC')::date AS day,
           d.category,
           count(*)::bigint AS actions,
           sum(d.risk_score)::bigint AS score_sum,
           max(d.risk_score)::smallint AS score_max
      FROM reinly.decisions d
      JOIN reinly.actions a ON a.id = d.action_id
     GROUP BY d.tenant_id, a.agent_id, (d.decided_at AT TIME ZONE 'UTC')::date, d.category
    WITH DATA
    """,
    "CREATE UNIQUE INDEX ux_analytics_risk_daily ON reinly.analytics_risk_daily "
    "(tenant_id, agent_id, day, category)",
    """
    CREATE TABLE reinly.analytics_refresh (
      name         text NOT NULL,
      refreshed_at timestamptz NOT NULL,
      CONSTRAINT pk_analytics_refresh PRIMARY KEY (name)
    )
    """,
    "INSERT INTO reinly.analytics_refresh (name, refreshed_at) VALUES ('risk_daily', now())",
    """
    CREATE TABLE reinly.alert_rules (
      id               text NOT NULL,
      tenant_id        text NOT NULL,
      name             text NOT NULL,
      metric           text NOT NULL,
      agent_id         text,
      threshold        numeric(14, 4) NOT NULL,
      window_minutes   integer NOT NULL DEFAULT 60,
      cooldown_minutes integer NOT NULL DEFAULT 60,
      enabled          boolean NOT NULL DEFAULT true,
      created_by       text NOT NULL,
      created_at       timestamptz NOT NULL DEFAULT now(),
      updated_at       timestamptz NOT NULL DEFAULT now(),
      last_fired_at    timestamptz,
      CONSTRAINT pk_alert_rules PRIMARY KEY (id),
      CONSTRAINT ck_alert_rules_id_format CHECK (id ~ '^alr_[0-9A-HJKMNP-TV-Z]{26}$'),
      CONSTRAINT ck_alert_rules_metric CHECK (metric IN (
        'action_count', 'blocked_count', 'high_risk_count', 'avg_risk_score',
        'pending_approvals', 'oldest_pending_approval_minutes', 'cost_usd', 'anomalies')),
      CONSTRAINT ck_alert_rules_threshold_not_negative CHECK (threshold >= 0),
      CONSTRAINT ck_alert_rules_window_range CHECK (window_minutes BETWEEN 5 AND 10080),
      CONSTRAINT ck_alert_rules_cooldown_range CHECK (cooldown_minutes BETWEEN 5 AND 10080),
      CONSTRAINT uq_alert_rules_tenant_id_name UNIQUE (tenant_id, name),
      CONSTRAINT fk_alert_rules_tenant_id_tenants
        FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
      CONSTRAINT fk_alert_rules_agent_id_agents
        FOREIGN KEY (agent_id) REFERENCES reinly.agents (id),
      CONSTRAINT fk_alert_rules_created_by_users
        FOREIGN KEY (created_by) REFERENCES reinly.users (id)
    )
    """,
    """
    CREATE TABLE reinly.alert_events (
      id          bigint GENERATED ALWAYS AS IDENTITY,
      tenant_id   text NOT NULL,
      rule_id     text NOT NULL,
      value       numeric(20, 4) NOT NULL,
      threshold   numeric(14, 4) NOT NULL,
      detail      jsonb NOT NULL DEFAULT '{}'::jsonb,
      fired_at    timestamptz NOT NULL DEFAULT now(),
      notified_at timestamptz,
      CONSTRAINT pk_alert_events PRIMARY KEY (id),
      CONSTRAINT fk_alert_events_tenant_id_tenants
        FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
      CONSTRAINT fk_alert_events_rule_id_alert_rules
        FOREIGN KEY (rule_id) REFERENCES reinly.alert_rules (id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX ix_alert_events_tenant_id_fired_at ON reinly.alert_events (tenant_id, fired_at)",
    "CREATE INDEX ix_alert_events_unsent ON reinly.alert_events (fired_at) "
    "WHERE notified_at IS NULL",
    """
    CREATE TABLE reinly.report_runs (
      tenant_id text NOT NULL,
      week      text NOT NULL,
      sent_at   timestamptz NOT NULL DEFAULT now(),
      CONSTRAINT pk_report_runs PRIMARY KEY (tenant_id, week),
      CONSTRAINT ck_report_runs_week_format CHECK (week ~ '^[0-9]{4}-W[0-9]{2}$'),
      CONSTRAINT fk_report_runs_tenant_id_tenants
        FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id)
    )
    """,
]

DOWNGRADE = [
    "DROP TABLE reinly.report_runs",
    "DROP TABLE reinly.alert_events",
    "DROP TABLE reinly.alert_rules",
    "DROP TABLE reinly.analytics_refresh",
    "DROP MATERIALIZED VIEW reinly.analytics_risk_daily",
    "DROP INDEX reinly.ix_approvals_tenant_id_created_at",
    "DROP INDEX reinly.ix_decisions_tenant_id_decided_at",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
