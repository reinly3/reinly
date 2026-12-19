"""Policy endpoints (OpenAPI tag policies)."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Path, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from reinly_server.actions.canonical import ActionInvalidError, canonicalise
from reinly_server.agents.models import Agent
from reinly_server.auth.deps import require_roles
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.deps import SessionDep
from reinly_server.core.errors import NotFoundError, ValidationFailedError
from reinly_server.policies.engine import ActionInput, PolicyResult
from reinly_server.policies.service import DocumentView, PolicyService, ValidationOutcome
from reinly_server.risk.engine import Assessment, combine, unavailable
from reinly_server.risk.service import RiskService

router = APIRouter(tags=["policies"])
logger = logging.getLogger("reinly.policies")

AnyAdmin = Annotated[AdminPrincipal, require_roles("superadmin", "approver", "auditor")]
SuperAdmin = Annotated[AdminPrincipal, require_roles("superadmin")]
Author = Annotated[AdminPrincipal, require_roles("superadmin", "approver")]
Exporter = Annotated[AdminPrincipal, require_roles("superadmin", "auditor")]
PolicyIdPath = Annotated[str, Path(pattern=r"^pol_[0-9A-HJKMNP-TV-Z]{26}$")]


def policy_service(session: SessionDep) -> PolicyService:
    return PolicyService(session)


Policies = Annotated[PolicyService, Depends(policy_service)]


class PolicyWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_yaml: str = Field(max_length=262_144)
    change_note: str | None = Field(default=None, max_length=1000)


class RollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    to_version: int = Field(ge=1)
    change_note: str = Field(max_length=1000)


class ValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_yaml: str = Field(max_length=1_048_576)


class ImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_yaml: str = Field(max_length=1_048_576)
    mode: Literal["merge", "replace"]
    change_note: str | None = Field(default=None, max_length=1000)


class SimulateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(pattern=r"^agt_[0-9A-HJKMNP-TV-Z]{26}$")
    action: dict[str, Any]
    enforcement: Literal["gateway", "advisory"] | None = None
    draft_source_yaml: str | None = Field(default=None, max_length=1_048_576)


class PolicyDocumentOut(BaseModel):
    policy_id: str
    kind: Literal["Policy", "Role"]
    name: str
    version: int
    content: dict[str, Any]
    source_yaml: str | None = None
    policy_set_version: int | None = None
    updated_by: str | None = None
    updated_at: datetime

    @classmethod
    def of(cls, view: DocumentView) -> PolicyDocumentOut:
        return cls(
            policy_id=view.document.id,
            kind=view.document.kind,
            name=view.document.name,
            version=view.version.version,
            content=view.version.content,
            source_yaml=view.version.source_yaml,
            policy_set_version=view.policy_set_version,
            updated_by=view.version.created_by,
            updated_at=view.version.created_at,
        )


class PolicyVersionOut(BaseModel):
    version: int
    change_note: str | None
    source_yaml: str | None = None
    created_by: str | None
    created_at: datetime


class ValidationResultOut(BaseModel):
    valid: bool
    errors: list[dict[str, str]]
    warnings: list[dict[str, str]]

    @classmethod
    def of(cls, outcome: ValidationOutcome) -> ValidationResultOut:
        return cls(
            valid=outcome.valid,
            errors=[e.as_dict() for e in outcome.errors],
            warnings=[w.as_dict() for w in outcome.warnings],
        )


class SimulateResultOut(BaseModel):
    decision: dict[str, Any]
    risk_explanation: dict[str, Any]
    action_hash: str
    resource: str
    dry_run_matches: list[dict[str, Any]]
    approval: dict[str, Any] | None = None
    outside_agent_roles: bool = False
    policy_set_version: int | None = None


# ------------------------------------------------------------------ documents


@router.get(
    "/v1/policies", operation_id="listPolicyDocuments", response_model=list[PolicyDocumentOut]
)
async def list_policy_documents(
    admin: AnyAdmin, service: Policies, kind: Literal["Policy", "Role"] | None = None
) -> list[PolicyDocumentOut]:
    return [PolicyDocumentOut.of(v) for v in await service.list_documents(admin.tenant_id, kind)]


@router.post(
    "/v1/policies",
    operation_id="createPolicyDocument",
    status_code=201,
    response_model=PolicyDocumentOut,
)
async def create_policy_document(
    admin: SuperAdmin, body: PolicyWrite, service: Policies
) -> PolicyDocumentOut:
    return PolicyDocumentOut.of(await service.create(admin, body.source_yaml, body.change_note))


@router.get(
    "/v1/policies/export",
    operation_id="exportPolicies",
    response_class=Response,
    responses={200: {"content": {"application/yaml": {}}}},
)
async def export_policies(
    admin: Exporter, service: Policies, version: Annotated[int | None, Query(ge=1)] = None
) -> Response:
    text = await service.export(admin.tenant_id, version)
    return Response(
        text,
        media_type="application/yaml",
        headers={"Content-Disposition": 'attachment; filename="reinly-policies.yaml"'},
    )


@router.get(
    "/v1/policies/{policy_id}", operation_id="getPolicyDocument", response_model=PolicyDocumentOut
)
async def get_policy_document(
    admin: AnyAdmin, policy_id: PolicyIdPath, service: Policies
) -> PolicyDocumentOut:
    return PolicyDocumentOut.of(await service.get_document(admin.tenant_id, policy_id))


@router.put(
    "/v1/policies/{policy_id}",
    operation_id="updatePolicyDocument",
    response_model=PolicyDocumentOut,
)
async def update_policy_document(
    admin: SuperAdmin,
    policy_id: PolicyIdPath,
    body: PolicyWrite,
    service: Policies,
    if_match: Annotated[str, Header(alias="If-Match", max_length=20)],
) -> PolicyDocumentOut:
    view = await service.update(admin, policy_id, if_match, body.source_yaml, body.change_note)
    return PolicyDocumentOut.of(view)


@router.delete(
    "/v1/policies/{policy_id}",
    operation_id="deletePolicyDocument",
    summary="Soft-delete (history kept; creates a new policy set version)",
    status_code=204,
    response_class=Response,
)
async def delete_policy_document(
    admin: SuperAdmin, policy_id: PolicyIdPath, service: Policies
) -> Response:
    await service.delete_document(admin, policy_id)
    return Response(status_code=204)


@router.get(
    "/v1/policies/{policy_id}/versions",
    operation_id="listPolicyVersions",
    response_model=list[PolicyVersionOut],
)
async def list_policy_versions(
    admin: AnyAdmin, policy_id: PolicyIdPath, service: Policies
) -> list[PolicyVersionOut]:
    return [
        PolicyVersionOut(
            version=v.version,
            change_note=v.change_note,
            source_yaml=v.source_yaml,
            created_by=v.created_by,
            created_at=v.created_at,
        )
        for v in await service.versions(admin.tenant_id, policy_id)
    ]


@router.post(
    "/v1/policies/{policy_id}/rollback",
    operation_id="rollbackPolicyDocument",
    response_model=PolicyDocumentOut,
)
async def rollback_policy_document(
    admin: SuperAdmin, policy_id: PolicyIdPath, body: RollbackRequest, service: Policies
) -> PolicyDocumentOut:
    view = await service.rollback(admin, policy_id, body.to_version, body.change_note)
    return PolicyDocumentOut.of(view)


# ------------------------------------------------------------------ tools


@router.post(
    "/v1/policies/validate",
    operation_id="validatePolicyDocuments",
    summary="Schema validation + lint for one or more documents (nothing is saved)",
    response_model=ValidationResultOut,
)
async def validate_policy_documents(
    admin: Author, body: ValidateRequest, service: Policies
) -> ValidationResultOut:
    return ValidationResultOut.of(await service.validate(admin.tenant_id, body.source_yaml))


@router.post(
    "/v1/policies/import",
    operation_id="importPolicies",
    summary="Import documents; all-or-nothing, creates one policy set version",
    response_model=ValidationResultOut,
)
async def import_policies(
    admin: SuperAdmin, body: ImportRequest, service: Policies
) -> ValidationResultOut:
    outcome = await service.import_documents(admin, body.source_yaml, body.mode, body.change_note)
    return ValidationResultOut.of(outcome)


OUTCOME_ORDER = ("allow", "require_approval", "require_flagged_approval", "deny")
CATEGORY_OUTCOME = {
    "LOW": "allow",
    "MEDIUM": "require_approval",
    "HIGH": "require_flagged_approval",
    "PROHIBITED": "deny",
}


def _decision(result: PolicyResult, assessment: Assessment | None) -> dict[str, Any]:
    """Preview of the decision: policy first, then the risk score can only make it stricter.

    The full decision engine (Phase 8) applies the same order. When risk scoring failed
    (``assessment`` is None) the preview is a block with GOVERNANCE_ERROR: fail closed.
    """
    if result.effect == "deny":
        outcome = "deny"
    elif result.effect == "approval":
        flagged = result.approval is not None and result.approval.flagged
        outcome = "require_flagged_approval" if flagged else "require_approval"
    else:
        outcome = "allow"
    matched = [m.as_dict() for m in result.enforced]
    if assessment is None:
        return {
            "outcome": "deny",
            "category": "PROHIBITED",
            "risk_score": 100,
            "reason_code": "GOVERNANCE_ERROR",
            "message": "risk assessment failed; the action would be blocked",
            "matched_rules": matched,
        }
    category = combine(result.effect, result.category_floor, assessment.category)
    risk_outcome = CATEGORY_OUTCOME[category]
    if OUTCOME_ORDER.index(risk_outcome) > OUTCOME_ORDER.index(outcome):
        outcome = risk_outcome
    return {
        "outcome": outcome,
        "category": category,
        "risk_score": assessment.score,
        "reason_code": result.reason_code,
        "message": result.message,
        "matched_rules": matched,
    }


@router.post(
    "/v1/policies/simulate",
    operation_id="simulateAction",
    summary="Evaluate a sample action against the current or a draft policy set (no action logged)",
    response_model=SimulateResultOut,
)
async def simulate_action(
    admin: Author, body: SimulateRequest, service: Policies, session: SessionDep
) -> SimulateResultOut:
    agent = await session.get(Agent, body.agent_id)
    if agent is None or agent.tenant_id != admin.tenant_id:
        raise NotFoundError(f"agent {body.agent_id} not found")
    try:
        canonical = canonicalise(body.action, admin.tenant_id, agent.id)
    except ActionInvalidError as error:
        raise ValidationFailedError(str(error), errors=error.errors) from error
    result = await service.evaluate(
        admin.tenant_id,
        agent,
        ActionInput(canonical.type, canonical.resource, canonical.hashed_payload["parameters"]),
        enforcement_mode=body.enforcement or agent.enforcement_mode,
        delegation_chain=tuple(canonical.context.get("delegation_chain") or ()),
        draft_source_yaml=body.draft_source_yaml,
    )
    assessment: Assessment | None
    try:
        environment, sensitivity = (await service.label_lookup(admin.tenant_id))(canonical.resource)
        assessment = await RiskService(session).assess(
            admin.tenant_id,
            agent,
            action_type=canonical.type,
            target=dict(canonical.hashed_payload["target"]),
            parameters=dict(canonical.hashed_payload["parameters"]),
            resource=canonical.resource,
            environment=environment,
            sensitivity=sensitivity,
            enforcement_mode=body.enforcement or agent.enforcement_mode,
        )
        explanation = dict(assessment.explanation)
    except (OSError, TimeoutError):
        raise  # database unavailable: 503 from the session dependency's handler
    except Exception as error:  # any scoring error must block, not allow
        logger.exception("risk assessment failed", extra={"tenant_id": admin.tenant_id})
        assessment = None
        explanation = unavailable(type(error).__name__)
    explanation["permission"] = {  # 7.1.9: shown, not scored (07 §3)
        "has_permission": result.reason_code != "NO_PERMISSION",
        "outside_agent_roles": result.outside_agent_roles,
    }
    return SimulateResultOut(
        decision=_decision(result, assessment),
        risk_explanation=explanation,
        action_hash=canonical.action_hash,
        resource=canonical.resource,
        dry_run_matches=[m.as_dict() for m in result.dry_run],
        approval=vars(result.approval) if result.approval else None,
        outside_agent_roles=result.outside_agent_roles,
        policy_set_version=result.policy_set_version,
    )
