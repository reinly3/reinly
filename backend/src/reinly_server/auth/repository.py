from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import select, update

from reinly_server.auth.models import User, UserSession
from reinly_server.core.repository import Repository


class UserRepository(Repository[User]):
    model = User

    async def find_by_email(self, email: str) -> Sequence[User]:
        """Users with this e-mail (one per tenant at most), locked for the login update."""
        result = await self.session.scalars(
            select(User).where(User.email == email).order_by(User.id).limit(2).with_for_update()
        )
        return result.all()

    async def get_in_tenant(self, tenant_id: str, user_id: str) -> User | None:
        return await self.session.scalar(
            select(User).where(User.id == user_id, User.tenant_id == tenant_id)
        )

    async def get_by_email_in_tenant(self, tenant_id: str, email: str) -> User | None:
        return await self.session.scalar(
            select(User).where(User.tenant_id == tenant_id, User.email == email)
        )


class SessionRepository(Repository[UserSession]):
    model = UserSession

    async def get_by_refresh_digest(self, digest: bytes) -> UserSession | None:
        return await self.session.scalar(
            select(UserSession).where(UserSession.refresh_token_hash == digest).with_for_update()
        )

    async def revoke_all_for_user(self, user_id: str, now: datetime) -> int:
        result = await self.session.execute(
            update(UserSession)
            .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        return int(getattr(result, "rowcount", 0) or 0)
