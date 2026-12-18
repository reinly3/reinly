"""Write audit entries in the caller's transaction (task 4.2.11).

An entry is committed together with the change it describes, or not at all. Payloads are
redacted before they are stored (US-LOG-04): the audit log must never become a secrets store.
"""

from __future__ import annotations

from typing import Any, Literal

from sqlalchemy import insert

from reinly_server.audit.models import AuditLog
from reinly_server.core.redaction import redact
from reinly_server.core.repository import Service
from reinly_server.core.request_context import current_request_id

ActorType = Literal["agent", "user", "system"]


class AuditService(Service):
    async def record(
        self,
        *,
        tenant_id: str,
        event_type: str,
        actor_type: ActorType,
        actor_id: str,
        subject_type: str,
        subject_id: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        await self.session.execute(
            insert(AuditLog).values(
                tenant_id=tenant_id,
                event_type=event_type,
                actor_type=actor_type,
                actor_id=actor_id,
                subject_type=subject_type,
                subject_id=subject_id,
                request_id=current_request_id(),
                data=redact(data or {}),
            )
        )
