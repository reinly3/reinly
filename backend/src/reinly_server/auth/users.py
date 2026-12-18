"""Dashboard user management used by the seed and the admin CLI (tasks 4.2.3, 4.2.12).

The HTTP endpoints for users (``/v1/admin/users``) come with the dashboard (Phase 13); until
then users are created with ``python -m reinly_server.auth.cli``.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.audit.service import AuditService
from reinly_server.auth.models import USER_ROLES, User
from reinly_server.auth.repository import SessionRepository, UserRepository
from reinly_server.core.errors import ConflictError, NotFoundError, ValidationFailedError
from reinly_server.core.ids import new_id
from reinly_server.core.repository import Service
from reinly_server.core.security import hash_password

_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}$")
GENERATED_PASSWORD_BYTES = 18  # 24 URL-safe characters


def generate_password() -> str:
    return secrets.token_urlsafe(GENERATED_PASSWORD_BYTES)


def normalise_email(email: str) -> str:
    value = email.strip().lower()
    if not _EMAIL_RE.match(value) or len(value) > 320:
        raise ValidationFailedError("invalid e-mail address")
    return value


@dataclass(frozen=True)
class Actor:
    type: Literal["user", "system"]
    id: str


SYSTEM = Actor(type="system", id="bootstrap")


class UserService(Service):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)
        self.users = UserRepository(self.session)
        self.sessions = SessionRepository(self.session)
        self.audit = AuditService(self.session)

    async def create(
        self,
        *,
        tenant_id: str,
        email: str,
        display_name: str,
        role: str,
        password: str,
        actor: Actor = SYSTEM,
    ) -> User:
        email = normalise_email(email)
        if role not in USER_ROLES:
            raise ValidationFailedError(f"role must be one of {', '.join(USER_ROLES)}")
        display_name = display_name.strip()
        if not 1 <= len(display_name) <= 200:
            raise ValidationFailedError("display name must be 1-200 characters")
        if await self.users.get_by_email_in_tenant(tenant_id, email) is not None:
            raise ConflictError(f"a user with e-mail {email} already exists")
        user = User(
            id=new_id("usr"),
            tenant_id=tenant_id,
            email=email,
            display_name=display_name,
            password_hash=await hash_password(password),
            role=role,
            status="active",
            failed_login_count=0,
            locked_until=None,
            created_at=datetime.now(UTC),
            last_login_at=None,
        )
        await self.users.add(user)
        await self.audit.record(
            tenant_id=tenant_id,
            event_type="user.created",
            actor_type=actor.type,
            actor_id=actor.id,
            subject_type="user",
            subject_id=user.id,
            data={"email": email, "role": role},
        )
        return user

    async def reset_password(
        self, *, tenant_id: str, email: str, password: str, actor: Actor = SYSTEM
    ) -> User:
        """Set a new password, unlock the account and end all its sessions."""
        user = await self.users.get_by_email_in_tenant(tenant_id, normalise_email(email))
        if user is None:
            raise NotFoundError("user not found")
        now = datetime.now(UTC)
        user.password_hash = await hash_password(password)
        user.failed_login_count = 0
        user.locked_until = None
        revoked = await self.sessions.revoke_all_for_user(user.id, now)
        await self.audit.record(
            tenant_id=tenant_id,
            event_type="user.password_reset",
            actor_type=actor.type,
            actor_id=actor.id,
            subject_type="user",
            subject_id=user.id,
            data={"revoked_sessions": revoked},
        )
        return user
