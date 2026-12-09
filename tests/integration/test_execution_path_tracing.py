"""L3 Execution Path Tracing Tests for unique META_QA, CHITCHAT, and timeline formatting."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from oda_adapters.local_adapters import SqliteQueryAdapter
from oda_adapters.mock_adapters import JsonlFileTracingAdapter, MockBIAdapter
from oda_agent.graph import OpenDataAgentGraph
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_core.ports import TracingPort
from oda_hub.in_process_client import InProcessHubClient
from oda_hub.yaml_repository import YamlFileHubRepository


def _make_traced_agent(
    tmp_path: Path,
    seeded_env: tuple[Path, Path],
) -> tuple[OpenDataAgentGraph, JsonlFileTracingAdapter]:
    pool_dir, demo_db = seeded_env
    runtime_db = tmp_path / "oda_runtime.db"
    tracer = JsonlFileTracingAdapter(tmp_path / "oda_traces.jsonl")
    assert isinstance(tracer, TracingPort)

    agent = OpenDataAgentGraph(
        hub_client=InProcessHubClient(YamlFileHubRepository(pool_dir)),
        query_port=SqliteQueryAdapter(demo_db),
        bi_port=MockBIAdapter(),
        runtime_store=SqliteRuntimeStore(runtime_db),
        checkpointer=SqliteCheckpointSaver(runtime_db),
        tracing_adapter=tracer,
    )
    return agent, tracer


def _nodes(state: dict[str, Any]) -> list[str]:
    return [step["node"] for step in state.get("execution_trace", [])]


def test_meta_qa_inventory_bypasses_sql_and_warehouse(
    tmp_path: Path, seeded_env: tuple[Path, Path]
) -> None:
    """META_QA queries list active catalog metadata directly without running SQL."""
    agent, _ = _make_traced_agent(tmp_path, seeded_env)
    out = agent.graph.invoke(
        {
            "session_id": "s_tr_7",
            "thread_id": "t_tr_7",
            "user_id": "u_analyst",
            "user_role": "user",
            "raw_query": "看一下现在有哪些指标",
        },
        config={"configurable": {"thread_id": "t_tr_7"}},
    )
    assert _nodes(out) == [
        "intake",
        "query_enhance",
        "context_match",
        "deliver_meta_qa",
        "archive_memory",
    ]
    assert out["deliverable_status"] == "meta_qa"
    assert not out.get("draft_sql")
    assert "sales_amt" in out["final_answer"]
    assert "DAU" in out["final_answer"]
    assert "valid_order" in out["final_answer"]

    out_tables = agent.graph.invoke(
        {
            "session_id": "s_tr_7b",
            "thread_id": "t_tr_7b",
            "user_id": "u_analyst",
            "user_role": "user",
            "raw_query": "现在有哪些表、数据源和在跑的任务",
        },
        config={"configurable": {"thread_id": "t_tr_7b"}},
    )
    assert _nodes(out_tables) == [
        "intake",
        "query_enhance",
        "context_match",
        "deliver_meta_qa",
        "archive_memory",
    ]
    assert "已配置数据源" in out_tables["final_answer"]
    assert "olap_warehouse" in out_tables["final_answer"]
    assert "角色：`None`" not in out_tables["final_answer"]
    assert "在跑任务与血缘关系" in out_tables["final_answer"]
    # Blacklisted table must never appear in META_QA output
    assert "hr_salary_secret" not in out_tables["final_answer"]


def test_chitchat_short_circuits_without_db_or_catalog(
    tmp_path: Path, seeded_env: tuple[Path, Path]
) -> None:
    """Greetings and capability questions short-circuit at intake without SQL or catalog recall."""
    agent, _ = _make_traced_agent(tmp_path, seeded_env)
    out = agent.graph.invoke(
        {
            "session_id": "s_tr_8",
            "thread_id": "t_tr_8",
            "user_id": "u_analyst",
            "user_role": "user",
            "raw_query": "你好",
        },
        config={"configurable": {"thread_id": "t_tr_8"}},
    )
    assert _nodes(out) == ["intake", "deliver_chitchat", "archive_memory"]
    assert out["deliverable_status"] == "chitchat"
    assert not out.get("draft_sql")
    assert "Open Data Agent" in out["final_answer"]


def test_format_trace_timeline_renders_human_readable_output(
    tmp_path: Path, seeded_env: tuple[Path, Path]
) -> None:
    """JsonlFileTracingAdapter.format_trace_timeline renders trace_id, nodes, and status."""
    agent, tracer = _make_traced_agent(tmp_path, seeded_env)
    agent.graph.invoke(
        {
            "session_id": "s_tr_timeline",
            "thread_id": "t_tr_timeline",
            "trace_id": "trace_timeline_check",
            "user_id": "u_dev",
            "user_role": "user",
            "raw_query": "你好",
        },
        config={"configurable": {"thread_id": "t_tr_timeline"}},
    )
    entries = tracer.query_traces(trace_id="trace_timeline_check")
    assert len(entries) >= 3
    timeline = JsonlFileTracingAdapter.format_trace_timeline(entries)
    assert "trace_timeline_check" in timeline
    assert "deliver_chitchat" in timeline
    assert "[OK" in timeline
