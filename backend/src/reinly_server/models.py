"""Import every ORM model so ``Base.metadata`` is complete (used by Alembic)."""

from reinly_server.core.db import Base
from reinly_server.tenancy.models import Tenant

__all__ = ["Base", "Tenant"]
