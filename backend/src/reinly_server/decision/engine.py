"""Decision engine (8.1-8.5): one place that turns policy and risk into an outcome.

Applies the table in 02-request-lifecycle.md §2, top row first:

1. global kill switch engaged                -> deny, PROHIBITED (KILL_SWITCH_ACTIVE)
   agent not active                          -> deny, PROHIBITED (AGENT_SUSPENDED)
2-3. policy deny / prohibited / no permission -> deny, PROHIBITED (policy's reason code)
4. any error or timeout                       -> raised; the action service blocks the
                                                 action with GOVERNANCE_ERROR
5. advisory agent above its max category      -> deny, category as computed
                                                 (GATEWAY_MODE_REQUIRED)
6. flagged approval rule or HIGH              -> require_flagged_approval, HIGH
7. approval rule or MEDIUM                    -> require_approval, MEDIUM
8. otherwise                                  -> allow, LOW

Risk is computed even when the policy denies, so the explanation is complete. A policy
deny can't be undone by any score, and the score can only make a decision stricter.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.evaluation import (
    Decision,
    EvaluationRequest,
    EvaluationUnavailableError,
)
from reinly_server.agents.models import Agent
from reinly_server.decision.table import Verdict, decide
from reinly_server.killswitch.service import KillSwitchService
from reinly_server.policies.engine import ActionInput
from reinly_server.policies.service import PolicyService
from reinly_server.risk.service import RiskService

__all__ = ["DecisionEngine", "Verdict", "decide"]


class DecisionEngine:
    """The real :class:`~reinly_server.actions.evaluation.Evaluator`, one per request."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.policies = PolicyService(session)
        self.risk = RiskService(session)

    async def evaluate(self, request: EvaluationRequest) -> Decision:
        agent = await self.session.scalar(
            select(Agent)
            .where(Agent.id == request.agent_id)
            .execution_options(populate_existing=True)
        )
        if agent is None or agent.tenant_id != request.tenant_id:
            raise EvaluationUnavailableError("agent not found")
        payload = request.hashed_payload
        parameters = dict(payload["parameters"])

        result = await self.policies.evaluate(
            request.tenant_id,
            agent,
            ActionInput(str(payload["type"]), request.resource, parameters),
            enforcement_mode=request.enforcement_mode,
            delegation_chain=request.delegation_chain,
        )
        if result.policy_set_version is None:
            raise EvaluationUnavailableError("the tenant has no policy set")
        psv = await self.policies.set_by_number(request.tenant_id, result.policy_set_version)

        rcv_id, config = await self.risk.current_for_decision(request.tenant_id)
        environment, sensitivity = (await self.policies.label_lookup(request.tenant_id))(
            request.resource
        )
        assessment = await self.risk.assess(
            request.tenant_id,
            agent,
            action_type=str(payload["type"]),
            target=dict(payload["target"]),
            parameters=parameters,
            resource=request.resource,
            environment=environment,
            sensitivity=sensitivity,
            enforcement_mode=request.enforcement_mode,
            config=config,
        )

        verdict = decide(
            agent_active=agent.status == "active",
            policy_effect=result.effect,
            policy_reason=result.reason_code,
            policy_category=result.category_floor,
            risk_category=assessment.category,
            enforcement_mode=request.enforcement_mode,
            max_advisory_category=agent.max_advisory_category,
            global_stop=await KillSwitchService(self.session).global_engaged(request.tenant_id),
        )
        explanation = dict(assessment.explanation)
        explanation["permission"] = {
            "has_permission": result.reason_code != "NO_PERMISSION",
            "outside_agent_roles": result.outside_agent_roles,
        }
        approval = None
        if verdict.outcome in ("require_approval", "require_flagged_approval"):
            options = result.approval
            approval = {
                "flagged": verdict.outcome == "require_flagged_approval",
                "min_approvers": options.min_approvers if options else 1,
                "ttl_minutes": options.ttl_minutes if options else 30,
                "forbid_owner_approval": options.forbid_owner_approval if options else False,
            }
        message = result.message
        if verdict.reason_code == "GATEWAY_MODE_REQUIRED":
            message = (
                f"{verdict.category} actions need gateway mode for this agent "
                f"(advisory limit {agent.max_advisory_category})."
            )
        return Decision(
            outcome=verdict.outcome,
            category=verdict.category,
            risk_score=assessment.score,
            reason_code=verdict.reason_code,
            message=message,
            matched_rules=[m.as_dict() for m in result.enforced],
            risk_explanation=explanation,
            policy_set_version_id=psv.id,
            risk_config_version_id=rcv_id,
            approval=approval,
            outside_agent_roles=result.outside_agent_roles,
        )
