from __future__ import annotations

from sqlalchemy import select

from reinly_server.core.repository import Repository
from reinly_server.tenancy.models import Tenant


class TenantRepository(Repository[Tenant]):
    model = Tenant

    async def get_by_name(self, name: str) -> Tenant | None:
        return await self.session.scalar(select(Tenant).where(Tenant.name == name))
