from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.core.errors import ConflictError, ValidationFailedError
from reinly_server.core.ids import new_id
from reinly_server.core.repository import Service
from reinly_server.policies.service import PolicyService
from reinly_server.tenancy.models import Tenant
from reinly_server.tenancy.repository import TenantRepository

MAX_NAME_LENGTH = 200


class TenantService(Service):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)
        self.tenants = TenantRepository(session)

    async def create(self, name: str) -> Tenant:
        name = name.strip()
        if not name or len(name) > MAX_NAME_LENGTH:
            raise ValidationFailedError(f"tenant name must be 1-{MAX_NAME_LENGTH} characters")
        if await self.tenants.get_by_name(name) is not None:
            raise ConflictError(f"tenant {name!r} already exists")
        tenant = await self.tenants.add(Tenant(id=new_id("ten"), name=name))
        # Safe on day one (US-POL-07): every new tenant starts with the default policy pack.
        await PolicyService(self.session).install_default_pack(tenant.id)
        return tenant

    async def get(self, tenant_id: str) -> Tenant:
        return await self.tenants.get_or_raise(tenant_id)
