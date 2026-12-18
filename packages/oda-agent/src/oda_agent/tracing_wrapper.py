"""Cross-cutting node span tracer and summary formatter for LangGraph StateGraph."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from langgraph.errors import GraphInterrupt

from oda_agent.state import AgentState


def summarize_node_step(node: str, state: AgentState, result: dict[str, Any]) -> str:
    if result.get("blocked_reason"):
        return f"BLOCKED: {str(result['blocked_reason'])[:72]}"
    dialect = state.get("target_dialect", "sqlite")
    qres = result.get("query_result", {})
    formatters: dict[str, Callable[[], str]] = {
        "intake": lambda: (
            f"intent={result.get('intent')} sql_only={result.get('sql_only')} "
            f"inline_chart={result.get('inline_chart')}"
        ),
        "query_enhance": lambda: f"canonical={str(result.get('canonical_query', ''))[:48]}",
        "context_match": lambda: (
            f"metrics={len(result.get('recalled_metrics', []))} "
            f"tables={len(result.get('recalled_tables', []))} "
            f"lineage={len(result.get('recalled_lineage', []))}"
        ),
        "complexity_check": lambda: (
            f"path={result.get('sop_path')} dialect={result.get('target_dialect')} "
            f"stage={result.get('current_stage') or 'none'}"
        ),
        "compile_or_draft": lambda: (
            f"ddl={bool(result.get('draft_ddl'))} "
            f"sql={bool(result.get('draft_sql'))} bi={bool(result.get('bi_draft'))}"
        ),
        "guardrails": lambda: f"PASS dialect={dialect}",
        "deliver_chitchat": lambda: "chitchat direct reply (0 DB calls)",
        "deliver_meta_qa": lambda: (
            f"meta_qa metrics={len(state.get('recalled_metrics', []))} "
            f"tables={len(state.get('recalled_tables', []))} "
            f"sources={len(state.get('recalled_data_sources', []))}"
        ),
        "deliver_sql_only": lambda: f"delivered {dialect} SQL (0 DB calls)",
        "execute_and_deliver": lambda: (
            f"rows={qres.get('row_count', 0)} ok={qres.get('ok')} "
            f"deliv={result.get('deliverable_status')}"
        ),
        "release_gate": lambda: (
            f"bundle={result.get('bundle_id')} status={result.get('status')}"
        ),
        "atomic_commit": lambda: (
            f"committed={result.get('committed_stages', [])} status={result.get('status')}"
        ),
    }
    fn = formatters.get(node)
    return fn() if fn is not None else str(result.get("status", "ok"))


def wrap_traced_node(
    node_name: str,
    fn: Callable[[AgentState], dict[str, Any]],
    *,
    tracing_adapter: Any | None,
    record_trace: Callable[[AgentState, str, dict[str, Any]], None],
) -> Callable[[AgentState], dict[str, Any]]:
    """Uniform full-path tracer wrapping every graph node (zero missed spans)."""

    def wrapped(state: AgentState) -> dict[str, Any]:
        t0 = time.perf_counter()
        ts = datetime.now(UTC).isoformat()
        trace_id = state.get("trace_id", "trace_default")
        session_id = state.get("session_id", "sess_default")
        try:
            result = fn(state)
        except GraphInterrupt:
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            record_trace(
                state,
                node_name,
                {
                    "timestamp": ts,
                    "node": node_name,
                    "outcome": "interrupted",
                    "latency_ms": latency_ms,
                    "stage": state.get("current_stage", ""),
                    "summary": f"PAUSED at {node_name} (awaiting human input)",
                },
            )
            raise
        except Exception as exc:
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            record_trace(
                state,
                node_name,
                {
                    "timestamp": ts,
                    "node": node_name,
                    "outcome": "error",
                    "latency_ms": latency_ms,
                    "summary": f"ERROR: {exc}",
                },
            )
            raise

        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        trace_id = result.get("trace_id") or trace_id
        outcome = (
            "blocked"
            if result.get("blocked_reason")
            else ("error" if result.get("status") == "failed" else "ok")
        )
        span: dict[str, Any] = {
            "timestamp": ts,
            "trace_id": trace_id,
            "session_id": session_id,
            "node": node_name,
            "outcome": outcome,
            "latency_ms": latency_ms,
            "sop_path": result.get("sop_path") or state.get("sop_path", ""),
            "stage": result.get("current_stage", state.get("current_stage", "")),
            "summary": summarize_node_step(node_name, state, result),
        }
        if tracing_adapter is not None:
            tracing_adapter.record_step(
                trace_id=trace_id,
                session_id=session_id,
                node=node_name,
                payload=span,
            )
        out = dict(result)
        out["execution_trace"] = [span]
        return out

    return wrapped
