"""Risk configuration API (7.2.6): GET and PUT /v1/risk/config."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, ConfigDict, Field

from reinly_server.auth.deps import require_roles
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.deps import SessionDep
from reinly_server.risk.service import ConfigView, RiskService

router = APIRouter(tags=["risk"])

Reader = Annotated[AdminPrincipal, require_roles("superadmin", "approver", "auditor")]
SuperAdmin = Annotated[AdminPrincipal, require_roles("superadmin")]


def risk_service(session: SessionDep) -> RiskService:
    return RiskService(session)


Risk = Annotated[RiskService, Depends(risk_service)]


class RiskConfigVersionOut(BaseModel):
    version: int
    content: dict[str, Any]
    change_note: str | None
    created_by: str | None
    created_at: datetime

    @classmethod
    def of(cls, view: ConfigView) -> RiskConfigVersionOut:
        return cls(
            version=view.version,
            content=view.content,
            change_note=view.change_note,
            created_by=view.created_by,
            created_at=view.created_at,
        )


class RiskConfigWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: dict[str, Any]
    change_note: str = Field(max_length=1000)


@router.get("/v1/risk/config", operation_id="getRiskConfig", response_model=RiskConfigVersionOut)
async def get_risk_config(admin: Reader, service: Risk, response: Response) -> RiskConfigVersionOut:
    view = await service.get(admin.tenant_id)
    response.headers["ETag"] = f'"{view.version}"'
    return RiskConfigVersionOut.of(view)


@router.put(
    "/v1/risk/config",
    operation_id="updateRiskConfig",
    summary="Replace the risk configuration (creates a new version; audited)",
    response_model=RiskConfigVersionOut,
)
async def update_risk_config(
    admin: SuperAdmin,
    body: RiskConfigWrite,
    service: Risk,
    response: Response,
    if_match: Annotated[str, Header(alias="If-Match", max_length=20)],
) -> RiskConfigVersionOut:
    view = await service.update(admin, if_match, body.content, body.change_note)
    response.headers["ETag"] = f'"{view.version}"'
    return RiskConfigVersionOut.of(view)
