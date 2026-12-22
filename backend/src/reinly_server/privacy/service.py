"""Data retention, erasure and export (task 18.7, docs/operations/privacy.md).

* :func:`purge_action_data` removes what an agent sent (parameters, context) and what came
  back (execution result) from **finished** actions older than the retention period. The
  action hash, type, resource, status, decision, approvals and the audit trail stay, so the
  record still proves what was decided and by whom. The database guard allows exactly this
  change and nothing more (migration 0014).
* :func:`purge_old_sessions` deletes expired login sessions (they hold IP addresses and
  user agents).
* :func:`erase_user` removes a dashboard user's personal data (name, e-mail, password, SSO
  link), ends their sessions and disables the account. The id stays, because audit entries
  and approval votes refer to it; the audit log is append-only and is kept for security
  and accountability (see the doc for what that means for data-subject requests).
* :func:`export_user` gathers what Reinly holds about one user, for an access request.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Action, Execution
from reinly_server.approvals.models import ApprovalDecision
from reinly_server.audit.models import AuditLog
from reinly_server.audit.service import AuditService
from reinly_server.auth.models import User, UserSession

PURGED = {"_purged": True}
ERASED_NAME = "Erased user"


class PrivacyError(ValueError):
    pass


@dataclass(frozen=True)
class PurgeResult:
    actions: int
    cutoff: datetime


def _now() -> datetime:
    return datetime.now(UTC)


async def purge_action_data(
    session: AsyncSession,
    retention_days: int,
    *,
    batch: int = 500,
    now: datetime | None = None,
) -> PurgeResult:
    """Purge one batch of finished actions older than the cutoff; commit is the caller's."""
    cutoff = (now or _now()) - timedelta(days=retention_days)
    rows = (
        await session.execute(
            select(Action.id, Action.tenant_id, Action.canonical_action)
            .where(
                Action.completed_at.is_not(None),
                Action.completed_at < cutoff,
                Action.parameters_purged_at.is_(None),
            )
            .order_by(Action.completed_at)
            .limit(batch)
            .with_for_update(skip_locked=True)
        )
    ).all()
    if not rows:
        return PurgeResult(0, cutoff)
    purged_at = now or _now()
    by_tenant: dict[str, int] = {}
    for action_id, tenant_id, payload in rows:
        await session.execute(
            update(Action)
            .where(Action.id == action_id)
            .values(
                canonical_action={**payload, "parameters": PURGED},
                context={},
                parameters_purged_at=purged_at,
            )
        )
        by_tenant[tenant_id] = by_tenant.get(tenant_id, 0) + 1
    ids = [r[0] for r in rows]
    await session.execute(
        update(Execution).where(Execution.action_id.in_(ids)).values(result=PURGED)
    )
    audit = AuditService(session)
    for tenant_id, count in by_tenant.items():
        await audit.record(
            tenant_id=tenant_id, event_type="privacy.action_data_purged", actor_type="system",
            actor_id="retention", subject_type="tenant", subject_id=tenant_id,
            data={"actions": count, "completed_before": cutoff.isoformat(),
                  "retention_days": retention_days},
        )  # fmt: skip
    return PurgeResult(len(rows), cutoff)


async def purge_old_sessions(
    session: AsyncSession, retention_days: int, *, now: datetime | None = None
) -> int:
    cutoff = (now or _now()) - timedelta(days=retention_days)
    result = await session.execute(
        delete(UserSession).where(UserSession.expires_at < cutoff).returning(UserSession.id)
    )
    return len(result.all())


async def erase_user(
    session: AsyncSession, tenant_id: str, user_id: str, *, actor: str, reason: str
) -> User:
    """Erase one user's personal data. Refuses to remove the tenant's last SuperAdmin."""
    user = await session.scalar(
        select(User).where(User.id == user_id, User.tenant_id == tenant_id).with_for_update()
    )
    if user is None:
        raise PrivacyError("no such user in this tenant")
    if user.erased_at is not None:
        raise PrivacyError("this user has already been erased")
    if user.role == "superadmin" and user.status == "active":
        others = await session.scalar(
            select(func.count())
            .select_from(User)
            .where(
                User.tenant_id == tenant_id,
                User.role == "superadmin",
                User.status == "active",
                User.id != user_id,
            )
        )
        if not others:
            raise PrivacyError("refusing to erase the tenant's last active SuperAdmin")
    now = _now()
    user.email = f"erased+{user.id.lower()}@erased.invalid"
    user.display_name = ERASED_NAME
    user.password_hash = None
    user.oidc_issuer = None
    user.oidc_subject = None
    user.status = "disabled"
    user.erased_at = now
    await session.execute(
        update(UserSession)
        .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    await session.execute(
        update(UserSession).where(UserSession.user_id == user.id).values(ip=None, user_agent=None)
    )
    await AuditService(session).record(
        tenant_id=tenant_id, event_type="user.erased", actor_type="system", actor_id=actor,
        subject_type="user", subject_id=user.id, data={"reason": reason[:500]},
    )  # fmt: skip
    return user


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


async def export_user(session: AsyncSession, tenant_id: str, user_id: str) -> dict[str, Any]:
    """Everything Reinly holds about one dashboard user, as JSON-ready data."""
    user = await session.scalar(select(User).where(User.id == user_id, User.tenant_id == tenant_id))
    if user is None:
        raise PrivacyError("no such user in this tenant")
    sessions = (
        await session.scalars(select(UserSession).where(UserSession.user_id == user_id))
    ).all()
    votes = (
        await session.scalars(select(ApprovalDecision).where(ApprovalDecision.user_id == user_id))
    ).all()
    entries = (
        await session.scalars(
            select(AuditLog)
            .where(
                AuditLog.tenant_id == tenant_id,
                ((AuditLog.actor_id == user_id) | (AuditLog.subject_id == user_id)),
            )
            .order_by(AuditLog.occurred_at)
        )
    ).all()
    return {
        "user": {
            "id": user.id, "email": user.email, "display_name": user.display_name,
            "role": user.role, "status": user.status, "sso_linked": user.oidc_subject is not None,
            "last_login_at": _iso(user.last_login_at), "erased_at": _iso(user.erased_at),
        },
        "sessions": [
            {"id": s.id, "created_at": _iso(s.created_at), "expires_at": _iso(s.expires_at),
             "revoked_at": _iso(s.revoked_at), "ip": str(s.ip) if s.ip else None,
             "user_agent": s.user_agent}
            for s in sessions
        ],
        "approval_votes": [
            {"approval_id": v.approval_id, "vote": v.vote, "reason": v.reason,
             "voted_at": _iso(v.decided_at)}
            for v in votes
        ],
        "audit_entries": [
            {"event_type": e.event_type, "occurred_at": _iso(e.occurred_at),
             "actor_id": e.actor_id, "subject_id": e.subject_id, "data": e.data}
            for e in entries
        ],
    }  # fmt: skip
