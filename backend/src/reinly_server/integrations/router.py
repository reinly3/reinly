"""Integration endpoints (17.9-17.11). See docs/architecture/24-integrations.md."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel
from sqlalchemy import select

from reinly_server.auth.deps import require_roles
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.deps import ContainerDep, SessionDep
from reinly_server.core.errors import NotFoundError
from reinly_server.core.security import AuthError
from reinly_server.integrations import slack
from reinly_server.integrations.models import ExportCursor

router = APIRouter(tags=["integrations"])
SuperAdmin = Annotated[AdminPrincipal, require_roles("superadmin")]


@router.post(
    "/v1/integrations/slack/interactions",
    operation_id="slackInteractions",
    summary="Slack button presses (signed by Slack); records approval votes",
    status_code=200,
    response_class=Response,
)
async def slack_interactions(
    request: Request, container: ContainerDep, session: SessionDep
) -> Response:
    settings = container.settings
    if not slack.enabled(settings) or settings.slack_signing_secret is None:
        raise NotFoundError("Slack is not configured")
    body = await request.body()
    if len(body) > 64_000 or not slack.verify_request(
        settings.slack_signing_secret.get_secret_value(),
        request.headers.get("X-Slack-Request-Timestamp"),
        body,
        request.headers.get("X-Slack-Signature"),
    ):
        raise AuthError("invalid Slack signature", reason="slack_signature")
    try:
        payload = slack.parse_interaction(body)
    except ValueError:
        return Response(status_code=200)
    reply = await slack.handle_interaction(container, session, payload)
    response_url = payload.get("response_url")
    if isinstance(response_url, str) and response_url:
        await slack.SlackApi(settings, container.integrations_http).respond(response_url, reply)
    return Response(status_code=200)


class ExportStatus(BaseModel):
    name: str
    last_id: int
    exported: int
    updated_at: datetime
    last_error: str | None


class IntegrationStatus(BaseModel):
    sso: dict[str, Any]
    slack: dict[str, Any]
    siem: list[ExportStatus]


@router.get(
    "/v1/integrations/status",
    operation_id="getIntegrationStatus",
    summary="Which integrations are configured, and how far SIEM export has got",
    response_model=IntegrationStatus,
)
async def integration_status(
    _admin: SuperAdmin, container: ContainerDep, session: SessionDep
) -> IntegrationStatus:
    s = container.settings
    cursors = list(await session.scalars(select(ExportCursor).order_by(ExportCursor.name)))
    return IntegrationStatus(
        sso={
            "enabled": bool(s.oidc_issuer),
            "issuer": s.oidc_issuer,
            "require_sso": s.oidc_require_sso,
            "jit": bool(s.oidc_jit_tenant_id),
        },
        slack={"enabled": slack.enabled(s), "channel": s.slack_channel},
        siem=[
            ExportStatus(
                name=c.name,
                last_id=c.last_id,
                exported=c.exported,
                updated_at=c.updated_at,
                last_error=c.last_error,
            )
            for c in cursors
        ],
    )
