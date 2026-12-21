"""Cost tracker (Phase 15): model pricing, LLM usage, agent budgets and budget alerts.

From docs/architecture/database/schema.sql (cost section), extended per
docs/architecture/22-cost-tracker.md: usage rows record where they came from (SDK report or
gateway-observed API call) and which price row was applied; budgets carry an alert threshold
and who set them; budget_alerts makes each alert fire once per agent, period and level.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-21
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
    CREATE TABLE reinly.model_pricing (
      id              text NOT NULL,
      tenant_id       text NOT NULL,
      provider        text NOT NULL,
      model           text NOT NULL,
      input_per_mtok  numeric(12, 6) NOT NULL,
      output_per_mtok numeric(12, 6) NOT NULL,
      effective_from  timestamptz NOT NULL DEFAULT now(),
      change_note     text,
      created_by      text,
      created_at      timestamptz NOT NULL DEFAULT now(),
      CONSTRAINT pk_model_pricing PRIMARY KEY (id),
      CONSTRAINT ck_model_pricing_id_format CHECK (id ~ '^prc_[0-9A-HJKMNP-TV-Z]{26}$'),
      CONSTRAINT ck_model_pricing_prices_not_negative
        CHECK (input_per_mtok >= 0 AND output_per_mtok >= 0),
      CONSTRAINT ck_model_pricing_names_lowercase
        CHECK (provider = lower(provider) AND model = lower(model)),
      CONSTRAINT uq_model_pricing_tenant_id_provider_model_effective_from
        UNIQUE (tenant_id, provider, model, effective_from),
      CONSTRAINT fk_model_pricing_tenant_id_tenants
        FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
      CONSTRAINT fk_model_pricing_created_by_users
        FOREIGN KEY (created_by) REFERENCES reinly.users (id)
    )
    """,
    """
    CREATE TABLE reinly.llm_usage (
      id            bigint GENERATED ALWAYS AS IDENTITY,
      tenant_id     text NOT NULL,
      agent_id      text NOT NULL,
      action_id     text,
      source        text NOT NULL,
      provider      text NOT NULL,
      model         text NOT NULL,
      input_tokens  integer NOT NULL,
      output_tokens integer NOT NULL,
      cost_usd      numeric(20, 10),
      pricing_id    text,
      occurred_at   timestamptz NOT NULL,
      received_at   timestamptz NOT NULL DEFAULT now(),
      CONSTRAINT pk_llm_usage PRIMARY KEY (id),
      CONSTRAINT ck_llm_usage_source CHECK (source IN ('sdk', 'gateway')),
      CONSTRAINT ck_llm_usage_tokens_not_negative CHECK (input_tokens >= 0 AND output_tokens >= 0),
      CONSTRAINT ck_llm_usage_priced_together CHECK ((cost_usd IS NULL) = (pricing_id IS NULL)),
      CONSTRAINT fk_llm_usage_tenant_id_tenants
        FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
      CONSTRAINT fk_llm_usage_agent_id_agents FOREIGN KEY (agent_id) REFERENCES reinly.agents (id),
      CONSTRAINT fk_llm_usage_action_id_actions
        FOREIGN KEY (action_id) REFERENCES reinly.actions (id),
      CONSTRAINT fk_llm_usage_pricing_id_model_pricing
        FOREIGN KEY (pricing_id) REFERENCES reinly.model_pricing (id)
    )
    """,
    "CREATE INDEX ix_llm_usage_tenant_id_occurred_at ON reinly.llm_usage (tenant_id, occurred_at)",
    "CREATE INDEX ix_llm_usage_agent_id_occurred_at ON reinly.llm_usage (agent_id, occurred_at)",
    "CREATE INDEX ix_llm_usage_unpriced ON reinly.llm_usage (tenant_id, provider, model) "
    "WHERE cost_usd IS NULL",
    """
    CREATE TABLE reinly.agent_budgets (
      agent_id      text NOT NULL,
      tenant_id     text NOT NULL,
      daily_usd     numeric(12, 2),
      monthly_usd   numeric(12, 2),
      alert_percent smallint NOT NULL DEFAULT 80,
      auto_suspend  boolean NOT NULL DEFAULT false,
      updated_by    text NOT NULL,
      updated_at    timestamptz NOT NULL DEFAULT now(),
      CONSTRAINT pk_agent_budgets PRIMARY KEY (agent_id),
      CONSTRAINT ck_agent_budgets_has_a_limit
        CHECK (daily_usd IS NOT NULL OR monthly_usd IS NOT NULL),
      CONSTRAINT ck_agent_budgets_limits_positive
        CHECK ((daily_usd IS NULL OR daily_usd > 0) AND (monthly_usd IS NULL OR monthly_usd > 0)),
      CONSTRAINT ck_agent_budgets_alert_percent_range CHECK (alert_percent BETWEEN 1 AND 100),
      CONSTRAINT fk_agent_budgets_agent_id_agents
        FOREIGN KEY (agent_id) REFERENCES reinly.agents (id),
      CONSTRAINT fk_agent_budgets_tenant_id_tenants
        FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
      CONSTRAINT fk_agent_budgets_updated_by_users
        FOREIGN KEY (updated_by) REFERENCES reinly.users (id)
    )
    """,
    """
    CREATE TABLE reinly.budget_alerts (
      id           bigint GENERATED ALWAYS AS IDENTITY,
      tenant_id    text NOT NULL,
      agent_id     text NOT NULL,
      period       text NOT NULL,
      period_start date NOT NULL,
      level        text NOT NULL,
      spent_usd    numeric(20, 10) NOT NULL,
      limit_usd    numeric(12, 2) NOT NULL,
      suspended    boolean NOT NULL DEFAULT false,
      created_at   timestamptz NOT NULL DEFAULT now(),
      notified_at  timestamptz,
      CONSTRAINT pk_budget_alerts PRIMARY KEY (id),
      CONSTRAINT ck_budget_alerts_period CHECK (period IN ('day', 'month')),
      CONSTRAINT ck_budget_alerts_level CHECK (level IN ('warning', 'exceeded')),
      CONSTRAINT uq_budget_alerts_agent_id_period_period_start_level
        UNIQUE (agent_id, period, period_start, level),
      CONSTRAINT fk_budget_alerts_tenant_id_tenants
        FOREIGN KEY (tenant_id) REFERENCES reinly.tenants (id),
      CONSTRAINT fk_budget_alerts_agent_id_agents
        FOREIGN KEY (agent_id) REFERENCES reinly.agents (id)
    )
    """,
    "CREATE INDEX ix_budget_alerts_unsent ON reinly.budget_alerts (created_at) "
    "WHERE notified_at IS NULL",
]

DOWNGRADE = [
    "DROP TABLE reinly.budget_alerts",
    "DROP TABLE reinly.agent_budgets",
    "DROP TABLE reinly.llm_usage",
    "DROP TABLE reinly.model_pricing",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
