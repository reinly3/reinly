"""Control-plane side of execution (10.1.2, 10.1.7): issue the token, call the gateway.

``run_on_gateway`` is called with the action locked in state ``approved`` (and its approval,
if any, already consumed). It moves the action to ``executing``, records and signs a
single-use token, **commits** (the gateway checks the committed state on its own), calls
the gateway over the internal network and records the result:

* outcome -> ``executions`` row (source ``gateway``) and ``succeeded`` / ``failed``;
* ``403 GATEWAY_REJECTED`` -> ``failed`` (``GATEWAY_REJECTED``) and a ``gateway.rejected``
  audit entry with the reason;
* ``503`` or the gateway can't be reached before the request is sent ->
  ``failed`` (``EXECUTOR_UNAVAILABLE``);
* no answer in time after sending -> the action stays ``executing`` and
  ``gateway.result_unknown`` is audited, since it may have run. Reconciling from the
  gateway's execution journal is a follow-up.
"""

from __future__ import annotations

import json
import logging
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Action, Execution
from reinly_server.audit.service import AuditService
from reinly_server.core.ids import new_id
from reinly_server.tokens.execution import TTL_S, ExecutionTokenSigner
from reinly_server.tokens.models import ExecutionToken

logger = logging.getLogger("reinly.gateway.client")
FINAL = {"succeeded": ("succeeded", None), "failed": ("failed", "EXECUTION_FAILED"),
         "timeout": ("failed", "EXECUTION_TIMEOUT"),
         "cancelled": ("cancelled", "CANCELLED_BY_KILL_SWITCH")}  # fmt: skip


def _time(value: Any, default: datetime) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return default
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@dataclass(frozen=True)
class GatewayRunner:
    """What the action service needs to execute through the gateway (None: no gateway)."""

    signer: ExecutionTokenSigner
    url: str
    timeout_s: float
    client: httpx.AsyncClient | None = None
    # TLS to the gateway (18.6): a context with a private CA and, for mTLS, the API's own
    # certificate; True means the system trust store.
    verify: ssl.SSLContext | bool = True


async def run_on_gateway(
    service: Any,
    action: Action,
    *,
    decision_id: str,
    approval_id: str | None,
    approval_nonce: bytes | None,
    signer: ExecutionTokenSigner,
    gateway_url: str,
    timeout_s: float,
    client: httpx.AsyncClient | None = None,
    verify: ssl.SSLContext | bool = True,
) -> Action:
    session = service.session
    await service.transition(action, "executing", None, "system", "gateway-client")
    token, claims = signer.sign(
        agent_id=action.agent_id, tenant_id=action.tenant_id, action_id=action.id,
        action_hash=action.action_hash, decision_id=decision_id, approval_id=approval_id,
        approval_nonce=approval_nonce,
    )  # fmt: skip
    session.add(
        ExecutionToken(
            jti=claims.jti, tenant_id=action.tenant_id, action_id=action.id,
            decision_id=decision_id, approval_id=approval_id, key_id=signer.key_id,
            issued_at=datetime.fromtimestamp(claims.issued_at, UTC),
            expires_at=datetime.fromtimestamp(claims.issued_at + TTL_S, UTC),
        )
    )  # fmt: skip
    await AuditService(session).record(
        tenant_id=action.tenant_id, event_type="execution.token_issued", actor_type="system",
        actor_id="token-signer", subject_type="action", subject_id=action.id,
        data={"jti": claims.jti, "decision_id": decision_id, "approval_id": approval_id,
              "key_id": signer.key_id, "expires_at": claims.expires_at},
    )  # fmt: skip
    await session.commit()

    own = client is None
    http = client or httpx.AsyncClient(timeout=timeout_s, trust_env=False, verify=verify)
    sent_at = datetime.now(UTC)
    try:
        response = await http.post(
            gateway_url.rstrip("/") + "/internal/v1/execute",
            json={"action_id": action.id, "token": token},
            timeout=timeout_s,
        )
    except (httpx.ConnectError, httpx.ConnectTimeout) as error:
        return await _unavailable(service, action, f"gateway unreachable: {type(error).__name__}")
    except httpx.HTTPError as error:
        await AuditService(session).record(
            tenant_id=action.tenant_id, event_type="gateway.result_unknown", actor_type="system",
            actor_id="gateway-client", subject_type="action", subject_id=action.id,
            data={"error": type(error).__name__, "jti": claims.jti},
        )  # fmt: skip
        return action
    finally:
        if own:
            await http.aclose()

    body: dict[str, Any]
    try:
        body = dict(response.json())
    except ValueError:
        body = {}
    if response.status_code == 403:
        await AuditService(session).record(
            tenant_id=action.tenant_id, event_type="gateway.rejected", actor_type="system",
            actor_id="gateway", subject_type="action", subject_id=action.id,
            data={"reason": str(body.get("reason", ""))[:500], "jti": claims.jti},
        )  # fmt: skip
        await service.transition(action, "failed", "GATEWAY_REJECTED", "system", "gateway")
        return action
    if response.status_code != 200 or body.get("status") not in FINAL:
        return await _unavailable(service, action, str(body.get("reason", "gateway error"))[:500])

    started = _time(body.get("started_at"), sent_at)
    finished = _time(body.get("finished_at"), datetime.now(UTC))
    if finished < started:
        finished = started
    status = str(body["status"])
    final, reason = FINAL[status]
    duration = max(0, int((finished - started).total_seconds() * 1000))
    session.add(
        Execution(
            id=new_id("exe"), tenant_id=action.tenant_id, action_id=action.id,
            token_jti=claims.jti, source="gateway", status=status, started_at=started,
            finished_at=finished, exit_code=body.get("exit_code"),
            http_status=body.get("http_status"), rows_affected=body.get("rows_affected"),
            result=dict(body.get("result") or {}), error_code=body.get("error_code"),
        )
    )  # fmt: skip
    if action.type == "api_call" and status == "succeeded":
        await _record_llm_usage(session, action, dict(body.get("result") or {}), finished)
    await AuditService(session).record(
        tenant_id=action.tenant_id, event_type="action.executed", actor_type="system",
        actor_id="gateway", subject_type="action", subject_id=action.id,
        data={"source": "gateway", "status": status, "duration_ms": duration,
              "exit_code": body.get("exit_code"), "http_status": body.get("http_status"),
              "rows_affected": body.get("rows_affected"), "error_code": body.get("error_code"),
              "jti": claims.jti},
    )  # fmt: skip
    await service.transition(action, final, reason, "system", "gateway", duration_ms=duration,
                             result_source="gateway")  # fmt: skip
    return action


async def _record_llm_usage(
    session: AsyncSession, action: Action, result: dict[str, Any], at: datetime
) -> None:
    """Cost of a governed call to an LLM API (15.5), read from the response's usage block."""
    from urllib.parse import urlsplit

    from reinly_server.costs.service import CostService

    try:
        url = str(action.canonical_action.get("target", {}).get("url", ""))
        host = urlsplit(url).hostname or ""
        raw = result.get("body")
        body = json.loads(raw) if isinstance(raw, str) and raw.lstrip().startswith("{") else None
    except (ValueError, AttributeError):
        return
    if host and body is not None:
        await CostService(session).record_gateway_call(action, host, body, at)


async def _unavailable(service: Any, action: Action, reason: str) -> Action:
    await AuditService(service.session).record(
        tenant_id=action.tenant_id, event_type="gateway.unavailable", actor_type="system",
        actor_id="gateway-client", subject_type="action", subject_id=action.id,
        data={"reason": reason},
    )  # fmt: skip
    await service.transition(action, "failed", "EXECUTOR_UNAVAILABLE", "system", "gateway-client")
    return action


async def cancel_in_flight(
    runner: GatewayRunner, tenant_id: str, agent_ids: list[str] | None
) -> int:
    """Ask the gateway to cancel running executions (kill switch, 11.8). Best effort.

    Returns how many the gateway cancelled (-1 if it couldn't be reached). Stopping does not
    depend on this: tokens are revoked and the gateway re-checks before every execution.
    """
    from reinly_server.tokens.execution import sign_control

    token = sign_control(runner.signer, tenant_id, agent_ids)
    own = runner.client is None
    http = runner.client or httpx.AsyncClient(timeout=5, trust_env=False, verify=runner.verify)
    try:
        response = await http.post(
            runner.url.rstrip("/") + "/internal/v1/cancel", json={"token": token}, timeout=5
        )
        response.raise_for_status()
        return int(response.json().get("cancelled", 0))
    except (httpx.HTTPError, ValueError) as error:
        logger.warning("gateway cancel failed", extra={"error": type(error).__name__})
        return -1
    finally:
        if own:
            await http.aclose()
