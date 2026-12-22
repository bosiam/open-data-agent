"""Unit & contract tests for OtlpTracingAdapter (Arize Phoenix / OTLP)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from oda_adapters.mock_adapters import JsonlFileTracingAdapter
from oda_core.ports import TracingPort


class _RecordingSpanEmitter:
    def __init__(self) -> None:
        self.spans: list[tuple[str, dict[str, Any]]] = []

    def emit(self, name: str, attributes: dict[str, Any]) -> None:
        self.spans.append((name, attributes))


class _FailingSpanEmitter:
    def emit(self, name: str, attributes: dict[str, Any]) -> None:
        raise ConnectionError(f"Phoenix collector unreachable for {name}")


def test_build_tracing_adapter_defaults_to_jsonl_and_activates_on_phoenix_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from oda_adapters.otel_tracing import OtlpTracingAdapter, build_tracing_adapter

    for key in ("ODA_TRACING_ADAPTER", "PHOENIX_COLLECTOR_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT"):
        monkeypatch.delenv(key, raising=False)

    log_path = tmp_path / "traces.jsonl"
    default_adapter = build_tracing_adapter(log_path)
    assert type(default_adapter) is JsonlFileTracingAdapter

    monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", "http://localhost:6006/v1/traces")
    phoenix_adapter = build_tracing_adapter(log_path)
    assert isinstance(phoenix_adapter, OtlpTracingAdapter)
    assert isinstance(phoenix_adapter, TracingPort)
    assert phoenix_adapter.endpoint == "http://localhost:6006/v1/traces"


def test_otlp_adapter_redacts_secrets_in_both_jsonl_and_emitted_spans(tmp_path: Path) -> None:
    from oda_adapters.otel_tracing import OtlpTracingAdapter

    emitter = _RecordingSpanEmitter()
    log_path = tmp_path / "traces.jsonl"
    adapter = OtlpTracingAdapter(
        log_path=log_path,
        endpoint="http://localhost:6006/v1/traces",
        span_emitter=emitter,
    )
    adapter.record_step(
        trace_id="trace_abc123",
        session_id="sess_01",
        node="intake",
        payload={"raw": "connect password=supersecret api_key=sk-1234567890abcdef1234"},
    )

    # Local JSONL still works for /trace and /api/admin/traces, with secrets redacted
    entries = adapter.query_traces(trace_id="trace_abc123")
    assert len(entries) == 1
    jsonl_text = log_path.read_text(encoding="utf-8")
    assert "supersecret" not in jsonl_text
    assert "sk-1234567890abcdef1234" not in jsonl_text

    # Emitted OTLP span preserves correlation IDs and redacts secrets
    assert len(emitter.spans) == 1
    span_name, attrs = emitter.spans[0]
    assert span_name == "oda.node.intake"
    assert attrs["oda.trace_id"] == "trace_abc123"
    assert attrs["oda.session_id"] == "sess_01"
    assert attrs["oda.node"] == "intake"
    assert "supersecret" not in attrs["oda.payload_json"]
    assert "sk-1234567890abcdef1234" not in attrs["oda.payload_json"]


def test_otlp_adapter_fails_open_when_collector_unreachable_or_sdk_missing(
    tmp_path: Path,
) -> None:
    from oda_adapters.otel_tracing import OtlpTracingAdapter

    log_path = tmp_path / "traces.jsonl"
    # 1. Collector unreachable -> must NOT raise, local JSONL still written
    failing_adapter = OtlpTracingAdapter(
        log_path=log_path,
        endpoint="http://127.0.0.1:6006/v1/traces",
        span_emitter=_FailingSpanEmitter(),
    )
    failing_adapter.record_step("trace_fail_open", "sess_02", "guardrails", {"outcome": "ok"})
    assert len(failing_adapter.query_traces(trace_id="trace_fail_open")) == 1
    assert failing_adapter.get_callbacks("trace_fail_open", "sess_02", "u1") == []

    # 2. Missing optional opentelemetry SDK -> degrades cleanly to local JSONL
    no_sdk_adapter = OtlpTracingAdapter(
        log_path=tmp_path / "traces_nosdk.jsonl",
        endpoint="http://localhost:6006/v1/traces",
        auto_setup_otel=False,
    )
    assert no_sdk_adapter.otlp_enabled is False
    no_sdk_adapter.record_step("trace_nosdk", "sess_03", "intake", {"outcome": "ok"})
    assert len(no_sdk_adapter.query_traces(trace_id="trace_nosdk")) == 1
