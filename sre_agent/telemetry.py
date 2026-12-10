"""OpenTelemetry: the agent's own spans, exported to the collector the platform names.

Nasiko injects the standard `OTEL_*` variables (OTEL_EXPORTER_OTLP_ENDPOINT,
OTEL_EXPORTER_OTLP_PROTOCOL, OTEL_SERVICE_NAME). With an endpoint set, spans go
there over OTLP; without one (a local run), spans are created but not exported.
CrewAI's own telemetry stays off (CREWAI_DISABLE_TELEMETRY, see __init__.py).

Spans: one per A2A turn (`sre_agent.turn`) and one per LLM call and tool call
(`sre_agent.llm`, `sre_agent.tool`). Each is a child of the inbound A2A request's
traceparent, so it lands in the same trace as the platform's own spans. The
activities read that traceparent from the workflow instance id (trace.py), so
spans from a workflow resumed after a restart still join the original trace.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

log = logging.getLogger("sre_agent.telemetry")

_initialized = False


def _exporter() -> Any:
    """The OTLP span exporter for OTEL_EXPORTER_OTLP_PROTOCOL (grpc unless http/*).
    Both read the endpoint and headers from the standard environment variables."""
    protocol = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_PROTOCOL") or os.environ.get(
        "OTEL_EXPORTER_OTLP_PROTOCOL", "grpc"
    )
    if protocol.startswith("http"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    else:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
    return OTLPSpanExporter()


def init_telemetry(service_name: str) -> None:
    """Install the global tracer provider (idempotent). OTEL_SDK_DISABLED=true skips it."""
    global _initialized
    if _initialized or os.environ.get("OTEL_SDK_DISABLED", "").lower() == "true":
        return
    _initialized = True
    name = os.environ.get("OTEL_SERVICE_NAME") or service_name
    provider = TracerProvider(resource=Resource.create({"service.name": name}))
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if endpoint:
        try:
            provider.add_span_processor(BatchSpanProcessor(_exporter()))
        except Exception as e:  # telemetry must never stop the agent
            log.warning("OTLP exporter not started: %s", e)
            endpoint = None
    trace.set_tracer_provider(provider)
    log.info("telemetry: service=%s export=%s", name, "on" if endpoint else "off (no OTEL_EXPORTER_OTLP_ENDPOINT)")


def parent_context(traceparent: str | None) -> Context:
    """The OTel context whose current span is the one `traceparent` names (empty if none)."""
    if not traceparent:
        return Context()
    return TraceContextTextMapPropagator().extract({"traceparent": traceparent})


@contextmanager
def span(name: str, traceparent: str | None, **attributes: Any) -> Iterator[Any]:
    """A span, child of `traceparent`; exceptions are recorded and re-raised."""
    tracer = trace.get_tracer("sre_agent")
    with tracer.start_as_current_span(name, context=parent_context(traceparent)) as s:
        for k, v in attributes.items():
            if v is not None:
                s.set_attribute(k, v)
        yield s


# Nasiko's node collector keeps an agent's span only when it carries a standard
# OpenTelemetry signal the platform reads (an error, a GenAI operation, or a network call)
# and drops the rest as framework plumbing. So every span this agent opens names its GenAI
# operation (OpenTelemetry GenAI semantic conventions). Token counts are left to the LLM
# router's own spans, which is where Nasiko bills usage from.
@contextmanager
def turn_span(traceparent: str | None, agent_name: str, **attributes: Any) -> Iterator[Any]:
    """The whole A2A turn: `invoke_agent`."""
    with span("sre_agent.turn", traceparent, **{
        "gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": agent_name, **attributes,
    }) as s:
        yield s


@contextmanager
def llm_span(traceparent: str | None, model: str, **attributes: Any) -> Iterator[Any]:
    """One model call made by the workflow: `chat`."""
    with span("sre_agent.llm", traceparent, **{
        "gen_ai.operation.name": "chat", "gen_ai.request.model": model, **attributes,
    }) as s:
        yield s


@contextmanager
def tool_span(traceparent: str | None, tool: str | None, **attributes: Any) -> Iterator[Any]:
    """One tool call made by the workflow: `execute_tool`."""
    with span("sre_agent.tool", traceparent, **{
        "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": tool, **attributes,
    }) as s:
        yield s
