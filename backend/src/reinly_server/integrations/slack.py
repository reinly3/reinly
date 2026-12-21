"""Approve and reject from Slack (17.9). See docs/architecture/24-integrations.md.

* **Notify:** a worker posts each pending approval of ``REINLY_SLACK_TENANT_ID`` to
  ``REINLY_SLACK_CHANNEL`` once (``slack_messages``), and updates the message when the
  approval is decided, expires or is cancelled. The message carries the agent, action type,
  resource and risk, never the action's parameters.
* **Decide:** Slack calls ``POST /v1/integrations/slack/interactions`` when someone presses
  Approve or Reject. The request must carry a valid Slack signature (HMAC-SHA256 with the
  signing secret, at most 5 minutes old). The Slack user is matched to a Reinly user by the
  e-mail on their Slack profile (``users:read.email``): an active approver or super admin in
  that tenant. The vote then goes through the same ``ApprovalService.vote`` as the dashboard,
  so self-approval, double votes, expiry and the action-hash binding are checked the same way.
* **Flagged (HIGH) approvals** need the typed confirmation phrase, which a button can't give:
  their message has Reject and "Open in Reinly" only.

Approvals are on the decision path. Anything that can't be verified (signature, user,
approval, Slack API) means no vote is recorded; the person is told why.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Action
from reinly_server.agents.models import Agent
from reinly_server.approvals.models import Approval
from reinly_server.approvals.service import DECIDING_ROLES, ApprovalService
from reinly_server.auth.models import User
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.config import Settings
from reinly_server.core.container import Container
from reinly_server.core.errors import ReinlyError
from reinly_server.decision.models import DecisionRecord
from reinly_server.integrations.models import SlackMessage

logger = logging.getLogger("reinly.slack")
MAX_SKEW_S = 300
BATCH = 50
TIMEOUT_S = 5.0
APPROVE, REJECT = "reinly_approve", "reinly_reject"


class SlackError(Exception):
    pass


def signature(secret: str, timestamp: str, body: bytes) -> str:
    base = b"v0:" + timestamp.encode() + b":" + body
    return "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()


def verify_request(
    secret: str, timestamp: str | None, body: bytes, given: str | None, now: float | None = None
) -> bool:
    """Slack's request signing: right HMAC and a timestamp within five minutes."""
    if not timestamp or not given or not timestamp.isdigit():
        return False
    if abs((now if now is not None else time.time()) - int(timestamp)) > MAX_SKEW_S:
        return False
    return hmac.compare_digest(signature(secret, timestamp, body), given)


def enabled(settings: Settings) -> bool:
    values = (
        settings.slack_bot_token,
        settings.slack_signing_secret,
        settings.slack_channel,
        settings.slack_tenant_id,
    )
    return all(v is not None for v in values)


class SlackApi:
    def __init__(self, settings: Settings, http: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self.http = http

    async def call(
        self, method: str, payload: dict[str, Any], *, form: bool = False
    ) -> dict[str, Any]:
        token = self.settings.slack_bot_token
        if token is None:
            raise SlackError("no bot token")
        url = f"{self.settings.slack_api_url.rstrip('/')}/{method}"
        headers = {"Authorization": f"Bearer {token.get_secret_value()}"}
        own = self.http is None
        http = self.http or httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False)
        try:
            if form:
                response = await http.post(url, data=payload, headers=headers)
            else:
                response = await http.post(url, json=payload, headers=headers)
            body = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise SlackError(f"{method}: {type(error).__name__}") from error
        finally:
            if own:
                await http.aclose()
        if not isinstance(body, dict) or not body.get("ok"):
            raise SlackError(
                f"{method}: {body.get('error') if isinstance(body, dict) else 'bad reply'}"
            )
        return body

    async def respond(self, response_url: str, text: str) -> None:
        """Ephemeral reply to the person who pressed the button (Slack's response_url only)."""
        parts = urlsplit(response_url)
        if parts.scheme != "https" or parts.hostname != "hooks.slack.com":
            logger.warning(
                "ignoring unexpected Slack response_url host", extra={"host": parts.hostname}
            )
            return
        own = self.http is None
        http = self.http or httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False)
        try:
            await http.post(
                response_url,
                json={"response_type": "ephemeral", "replace_original": False, "text": text},
            )
        except httpx.HTTPError:
            logger.warning("Slack response_url failed")
        finally:
            if own:
                await http.aclose()


# ------------------------------------------------------------------ messages


def _link(settings: Settings, approval_id: str) -> str | None:
    if not settings.dashboard_url:
        return None
    return f"{settings.dashboard_url.rstrip('/')}/approvals/{approval_id}"


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def approval_blocks(
    settings: Settings, approval: Approval, action: Action, agent: str, category: str, score: int
) -> list[dict[str, Any]]:
    title = "Flagged for approval (high risk)" if approval.flagged else "Approval needed"
    fields = [
        f"*Agent*\n{_escape(agent)}",
        f"*Action*\n`{action.type}`",
        f"*Target*\n`{_escape(action.resource)[:300]}`",
        f"*Risk*\n{category} ({score})",
    ]
    buttons: list[dict[str, Any]] = []
    if not approval.flagged:
        buttons.append(
            {
                "type": "button",
                "action_id": APPROVE,
                "style": "primary",
                "value": approval.id,
                "text": {"type": "plain_text", "text": "Approve"},
            }
        )
    buttons.append(
        {
            "type": "button",
            "action_id": REJECT,
            "style": "danger",
            "value": approval.id,
            "text": {"type": "plain_text", "text": "Reject"},
            "confirm": {
                "title": {"type": "plain_text", "text": "Reject this action?"},
                "text": {"type": "plain_text", "text": "The agent is told not to retry it."},
                "confirm": {"type": "plain_text", "text": "Reject"},
                "deny": {"type": "plain_text", "text": "Cancel"},
            },
        }
    )
    link = _link(settings, approval.id)
    if link:
        buttons.append(
            {
                "type": "button",
                "action_id": "reinly_open",
                "url": link,
                "text": {"type": "plain_text", "text": "Open in Reinly"},
            }
        )
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": title}},
        {"type": "section", "fields": [{"type": "mrkdwn", "text": f} for f in fields]},
    ]
    if approval.flagged:
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": "Approve high-risk actions in Reinly (confirmation phrase).",
                    }
                ],
            }
        )
    blocks.append({"type": "actions", "block_id": f"reinly:{approval.id}", "elements": buttons})
    return blocks


def outcome_blocks(approval: Approval, action: Action, agent: str) -> list[dict[str, Any]]:
    word = {
        "approved": "Approved",
        "consumed": "Approved",
        "rejected": "Rejected",
        "expired": "Expired",
        "cancelled": "Cancelled",
    }.get(approval.status, approval.status)
    text = f"*{word}*: `{action.type}` on `{_escape(action.resource)[:300]}` by {_escape(agent)}"
    if approval.final_reason:
        text += f"\n> {_escape(approval.final_reason)[:500]}"
    return [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]


async def notify_slack(container: Container) -> int:
    """Post new pending approvals; update messages whose approval is no longer pending."""
    settings, factory = container.settings, container.session_factory
    if not enabled(settings) or factory is None:
        return 0
    api = SlackApi(settings, container.integrations_http)
    done = 0
    async with factory() as session:
        rows = (
            await session.execute(
                select(
                    Approval, Action, Agent.name, DecisionRecord.category, DecisionRecord.risk_score
                )
                .join(Action, Action.id == Approval.action_id)
                .join(Agent, Agent.id == Action.agent_id)
                .join(DecisionRecord, DecisionRecord.id == Approval.decision_id)
                .outerjoin(SlackMessage, SlackMessage.approval_id == Approval.id)
                .where(
                    Approval.tenant_id == settings.slack_tenant_id,
                    Approval.status == "pending",
                    SlackMessage.approval_id.is_(None),
                )
                .order_by(Approval.created_at)
                .limit(BATCH)
                .with_for_update(of=Approval, skip_locked=True)
            )
        ).all()
        for approval, action, agent, category, score in rows:
            try:
                reply = await api.call(
                    "chat.postMessage",
                    {
                        "channel": settings.slack_channel,
                        "text": f"Approval needed: {action.type} on {action.resource}",
                        "blocks": approval_blocks(
                            settings, approval, action, agent, category, score
                        ),
                    },
                )
            except SlackError as error:
                logger.warning("Slack post failed", extra={"error": str(error)})
                break  # retried on the next pass
            session.add(
                SlackMessage(
                    approval_id=approval.id,
                    tenant_id=approval.tenant_id,
                    channel=str(reply.get("channel") or settings.slack_channel),
                    ts=str(reply["ts"]),
                )
            )
            done += 1
        await session.commit()
        done += await _close_finished(session, api)
        await session.commit()
    return done


async def _close_finished(
    session: AsyncSession, api: SlackApi, approval_id: str | None = None
) -> int:
    query = (
        select(SlackMessage, Approval, Action, Agent.name)
        .join(Approval, Approval.id == SlackMessage.approval_id)
        .join(Action, Action.id == Approval.action_id)
        .join(Agent, Agent.id == Action.agent_id)
        .where(SlackMessage.closed_at.is_(None), Approval.status != "pending")
        .limit(BATCH)
        .with_for_update(of=SlackMessage, skip_locked=True)
    )
    if approval_id:
        query = query.where(SlackMessage.approval_id == approval_id)
    closed = 0
    for message, approval, action, agent in (await session.execute(query)).all():
        try:
            await api.call(
                "chat.update",
                {
                    "channel": message.channel,
                    "ts": message.ts,
                    "text": f"{approval.status}: {action.type} on {action.resource}",
                    "blocks": outcome_blocks(approval, action, agent),
                },
            )
        except SlackError as error:
            logger.warning("Slack update failed", extra={"error": str(error)})
            continue
        message.closed_at = datetime.now(UTC)
        closed += 1
    return closed


# ------------------------------------------------------------------ interactions


async def slack_user(
    api: SlackApi, session: AsyncSession, settings: Settings, slack_id: str
) -> User:
    """The Reinly approver behind a Slack user (by verified profile e-mail, same tenant)."""
    try:
        info = await api.call("users.info", {"user": slack_id}, form=True)
    except SlackError as error:
        raise ReinlyError("couldn't look up your Slack profile, so nothing was recorded") from error
    user_info = info.get("user") or {}
    email = str((user_info.get("profile") or {}).get("email") or "").strip().lower()
    if not email or user_info.get("deleted") or user_info.get("is_bot"):
        raise ReinlyError("your Slack profile has no usable e-mail, so nothing was recorded")
    user = await session.scalar(
        select(User).where(User.tenant_id == settings.slack_tenant_id, User.email == email)
    )
    if user is None or user.status != "active":
        raise ReinlyError("you don't have an active Reinly account with your Slack e-mail")
    if user.role not in DECIDING_ROLES:
        raise ReinlyError("only approvers and super admins can decide approvals")
    return user


async def handle_interaction(
    container: Container, session: AsyncSession, payload: dict[str, Any]
) -> str:
    """Record a vote from a button press. Returns the reply for the person."""
    settings = container.settings
    api = SlackApi(settings, container.integrations_http)
    if payload.get("type") != "block_actions":
        return "Nothing to do."
    pressed = [a for a in payload.get("actions") or [] if a.get("action_id") in (APPROVE, REJECT)]
    if len(pressed) != 1:
        return "Nothing to do."
    button = pressed[0]
    approval_id = str(button.get("value") or "")
    vote = "approve" if button["action_id"] == APPROVE else "reject"
    slack_id = str((payload.get("user") or {}).get("id") or "")
    try:
        user = await slack_user(api, session, settings, slack_id)
        actor = AdminPrincipal(
            user_id=user.id,
            tenant_id=user.tenant_id,
            role=user.role,  # type: ignore[arg-type]
            session_id=f"slack:{slack_id}",
        )
        service = ApprovalService(session)
        reason = "Approved in Slack" if vote == "approve" else "Rejected in Slack"
        view = await service.vote(actor, approval_id, vote, reason, None)
        await _run_if_auto_execute(container, service, view)
        await session.commit()
    except ReinlyError as error:
        await session.rollback()
        reason = error.detail or error.code.value
        logger.info("Slack vote refused", extra={"approval_id": approval_id, "reason": reason})
        return f"Not recorded: {reason}"
    await _close_finished(session, api, approval_id)
    await session.commit()
    status = view.approval.status
    if vote == "reject":
        return "Rejected. The agent will be told not to retry."
    if status in ("approved", "consumed"):
        return "Approved."
    got, needed = view.approvals_received, view.approval.required_approvals
    return f"Your approval is recorded ({got} of {needed})."


async def _run_if_auto_execute(container: Container, service: ApprovalService, view: Any) -> None:
    """Same as the dashboard's approve endpoint: run approved gateway actions set to auto-run."""
    action = view.action
    runner = container.gateway_runner()
    if (
        view.approval.status == "approved"
        and action.auto_execute_on_approval
        and action.enforcement_mode == "gateway"
        and runner is not None
    ):
        from reinly_server.actions.service import ActionService

        actions = ActionService(service.session, gateway=runner)
        locked = await actions.get_for_tenant(action.tenant_id, action.id, lock=True)
        await actions.execute_approved(locked)


def parse_interaction(body: bytes) -> dict[str, Any]:
    from urllib.parse import parse_qs

    values = parse_qs(body.decode("utf-8", "replace"))
    raw = (values.get("payload") or [""])[0]
    data = json.loads(raw) if raw else {}
    return data if isinstance(data, dict) else {}
