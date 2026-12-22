"""Vendor-neutral OpenTelemetry (OTLP/HTTP) tracing adapter — Arize Phoenix ready.

Design invariants:
1. Optional dependency: works with zero OTel packages installed (gracefully degrades to JSONL).
2. Always preserves local `oda_traces.jsonl` so `/trace` & `/api/admin/traces` keep working.
3. Fail-open: unreachable OTLP collector never crashes or blocks the main agent flow.
4. Security redaction: every span payload passes through `redact_sensitive()` before export.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Protocol

from oda_adapters.mock_adapters import JsonlFileTracingAdapter, redact_sensitive

logger = logging.getLogger(__name__)

DEFAULT_PHOENIX_ENDPOINT = "http://localhost:6006/v1/traces"


class _SpanEmitter(Protocol):
    def emit(self, name: str, attributes: dict[str, Any]) -> None: ...


class _OtelSdkSpanEmitter:
    """Thin wrapper over OpenTelemetry TracerProvider + OTLP/HTTP exporter."""

    def __init__(self, endpoint: str, service_name: str = "open-data-agent") -> None:
        from opentelemetry import trace as otel_trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
        otel_trace.set_tracer_provider(provider)
        self._tracer = otel_trace.get_tracer(service_name)
        self._instrument_langchain_if_available(provider)

    @staticmethod
    def _instrument_langchain_if_available(provider: Any) -> None:
        try:
            from openinference.instrumentation.langchain import LangChainInstrumentor

            instrumentor = LangChainInstrumentor()
            if not getattr(instrumentor, "is_instrumented_by_opentelemetry", False):
                instrumentor.instrument(tracer_provider=provider)
        except Exception as exc:
            logger.debug("OpenInference LangChain instrumentation skipped: %s", exc)

    def emit(self, name: str, attributes: dict[str, Any]) -> None:
        with self._tracer.start_as_current_span(name) as span:
            for key, val in attributes.items():
                span.set_attribute(key, val)


class OtlpTracingAdapter(JsonlFileTracingAdapter):
    """Dual-sink TracingPort: local redacted JSONL + optional OTLP/HTTP (Arize Phoenix)."""

    def __init__(
        self,
        log_path: str | Path = "oda_traces.jsonl",
        *,
        endpoint: str | None = None,
        service_name: str = "open-data-agent",
        span_emitter: _SpanEmitter | None = None,
        auto_setup_otel: bool = True,
    ) -> None:
        super().__init__(log_path=log_path)
        self.endpoint = (
            endpoint
            or os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "").strip()
            or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
            or DEFAULT_PHOENIX_ENDPOINT
        )
        self._emitter: _SpanEmitter | None = span_emitter
        if self._emitter is None and auto_setup_otel:
            self._emitter = self._init_sdk_emitter(self.endpoint, service_name)

    @property
    def otlp_enabled(self) -> bool:
        return self._emitter is not None

    @staticmethod
    def _init_sdk_emitter(endpoint: str, service_name: str) -> _SpanEmitter | None:
        try:
            return _OtelSdkSpanEmitter(endpoint=endpoint, service_name=service_name)
        except ImportError:
            logger.info(
                "Optional observability packages not installed; falling back to local JSONL. "
                "Install with: uv sync --extra observability"
            )
            return None
        except Exception as exc:
            logger.warning("OTLP tracing init failed (failing open to JSONL): %s", exc)
            return None

    def record_step(
        self,
        trace_id: str,
        session_id: str,
        node: str,
        payload: dict[str, Any],
    ) -> None:
        super().record_step(trace_id, session_id, node, payload)
        if self._emitter is None:
            return
        safe_payload = redact_sensitive(json.dumps(payload, ensure_ascii=False, default=str))
        attrs: dict[str, Any] = {
            "openinference.span.kind": "CHAIN",
            "oda.trace_id": trace_id,
            "oda.session_id": session_id,
            "oda.node": node,
            "oda.payload_json": safe_payload,
        }
        try:
            self._emitter.emit(f"oda.node.{node}", attrs)
        except Exception as exc:
            logger.debug("OTLP span export failed (fail-open): %s", exc)


def build_tracing_adapter(log_path: str | Path) -> JsonlFileTracingAdapter:
    """Auto-select OtlpTracingAdapter when Phoenix/OTLP env is configured, else local JSONL."""
    mode = os.getenv("ODA_TRACING_ADAPTER", "").strip().lower()
    phoenix_ep = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "").strip()
    otlp_ep = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    if mode in ("phoenix", "otlp") or phoenix_ep or otlp_ep:
        return OtlpTracingAdapter(log_path=log_path, endpoint=phoenix_ep or otlp_ep or None)
    return JsonlFileTracingAdapter(log_path)
