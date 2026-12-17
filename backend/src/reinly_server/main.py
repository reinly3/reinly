"""Application factory (task 3.1.1).

Run locally::

    uvicorn reinly_server.main:create_app --factory --reload
    # or
    python -m reinly_server
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from reinly_server import __version__
from reinly_server.core.config import Settings, get_settings
from reinly_server.core.container import Container
from reinly_server.core.errors import install_error_handlers
from reinly_server.core.log_config import configure_logging
from reinly_server.core.middleware import RequestContextMiddleware
from reinly_server.health.router import router as health_router


def create_app(
    settings: Settings | None = None,
    *,
    container: Container | None = None,
    configure_logs: bool = True,
) -> FastAPI:
    """Build the FastAPI app.

    Pass ``container`` to use pre-built (e.g. fake) resources; otherwise they are created
    from ``settings`` at startup and closed at shutdown.
    """
    settings = settings or (container.settings if container else get_settings())
    if configure_logs:
        configure_logging(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owned = container is None
        app.state.container = container or Container.from_settings(settings)
        try:
            yield
        finally:
            if owned:
                await app.state.container.aclose()

    app = FastAPI(
        title="Reinly Governance API",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if settings.is_local else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.is_local else None,
    )
    if container is not None:
        app.state.container = container

    install_error_handlers(app)
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health_router)
    return app
