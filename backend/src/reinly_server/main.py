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
from opentelemetry.sdk.trace.export import SpanExporter

from reinly_server import __version__
from reinly_server.actions.router import router as actions_router
from reinly_server.agents.router import router as agents_router
from reinly_server.analytics.router import router as analytics_router
from reinly_server.approvals.router import router as approvals_router
from reinly_server.audit.router import router as audit_router
from reinly_server.auth.router import router as auth_router
from reinly_server.core.config import Settings, get_settings
from reinly_server.core.container import Container
from reinly_server.core.errors import install_error_handlers
from reinly_server.core.log_config import configure_logging
from reinly_server.core.metrics import Metrics
from reinly_server.core.metrics import router as metrics_router
from reinly_server.core.middleware import RequestContextMiddleware
from reinly_server.core.rate_limit import RateLimitMiddleware
from reinly_server.core.tracing import configure_tracing
from reinly_server.costs.router import router as costs_router
from reinly_server.dashboard.router import router as dashboard_router
from reinly_server.events.router import router as events_router
from reinly_server.health.router import router as health_router
from reinly_server.integrations.router import router as integrations_router
from reinly_server.killswitch.router import router as killswitch_router
from reinly_server.policies.router import router as policies_router
from reinly_server.risk.router import router as risk_router
from reinly_server.workers import Workers


def create_app(
    settings: Settings | None = None,
    *,
    container: Container | None = None,
    configure_logs: bool = True,
    span_exporter: SpanExporter | None = None,
) -> FastAPI:
    """Build the FastAPI app.

    Pass ``container`` to use pre-built (e.g. fake) resources; otherwise they are created
    from ``settings`` at startup and closed at shutdown. ``span_exporter`` turns tracing on
    with that exporter (tests); otherwise tracing follows the settings.
    """
    settings = settings or (container.settings if container else get_settings())
    if configure_logs:
        configure_logging(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owned = container is None
        app.state.container = container or Container.from_settings(settings)
        app.state.container.metrics = app.state.metrics
        # Background loops only for a real container (tests pass fakes and drive them directly).
        workers = Workers(app.state.container) if owned else None
        if workers is not None:
            workers.start()
        try:
            yield
        finally:
            if workers is not None:
                await workers.stop()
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

    metrics = Metrics(service=settings.service_name, env=settings.env)
    app.state.metrics = metrics

    install_error_handlers(app)
    # add_middleware puts each new middleware outside the previous ones, so requests pass
    # through: [tracing] -> RequestContext (request ID, access log, metrics) -> RateLimit -> app
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(RequestContextMiddleware, metrics=metrics)
    configure_tracing(app, settings, exporter=span_exporter)
    app.include_router(health_router)
    app.include_router(metrics_router)
    app.include_router(auth_router)
    app.include_router(agents_router)
    app.include_router(actions_router)
    app.include_router(audit_router)
    app.include_router(policies_router)
    app.include_router(risk_router)
    app.include_router(approvals_router)
    app.include_router(killswitch_router)
    app.include_router(events_router)
    app.include_router(dashboard_router)
    app.include_router(costs_router)
    app.include_router(analytics_router)
    app.include_router(integrations_router)
    return app
