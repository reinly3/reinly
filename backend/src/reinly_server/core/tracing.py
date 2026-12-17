"""OpenTelemetry tracing (task 3.2.5).

Off by default. Set ``REINLY_OTEL_EXPORTER_OTLP_ENDPOINT`` (e.g.
``http://otel-collector:4318``) to export spans over OTLP/HTTP. The local stack has an
optional Jaeger (``make stack-observability``).

* Server spans for every request, except health and metrics endpoints.
* Incoming W3C ``traceparent`` headers are honoured, so a trace started in the SDK
  continues here.
* Log lines carry ``trace_id`` / ``span_id`` (``log_config``) so logs and traces link up.
* The tracer provider is attached to the app, not set globally, so tests can pass their
  own exporter.
"""

from __future__ import annotations

from fastapi import FastAPI
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

from reinly_server import __version__
from reinly_server.core.config import Settings

EXCLUDED_URLS = "healthz,readyz,metrics"


def configure_tracing(
    app: FastAPI, settings: Settings, *, exporter: SpanExporter | None = None
) -> TracerProvider | None:
    """Instrument ``app`` if an exporter is given or an OTLP endpoint is configured."""
    if exporter is None and not settings.otel_exporter_otlp_endpoint:
        return None
    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": settings.service_name,
                "service.version": __version__,
                "deployment.environment": settings.env,
            }
        ),
        sampler=ParentBased(TraceIdRatioBased(settings.otel_sample_ratio)),
    )
    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    else:
        endpoint = str(settings.otel_exporter_otlp_endpoint).rstrip("/") + "/v1/traces"
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, excluded_urls=EXCLUDED_URLS)
    app.state.tracer_provider = provider
    return provider
