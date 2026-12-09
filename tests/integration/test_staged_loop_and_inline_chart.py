"""Integration tests for M2-01: Staged Domain-Owner Approval Loop & Inline Chart (No BI)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from langgraph.types import Command
from oda_adapters.local_adapters import SqliteQueryAdapter
from oda_adapters.mock_adapters import JsonlFileTracingAdapter, MockBIAdapter
from oda_agent.graph import OpenDataAgentGraph
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_hub.in_process_client import InProcessHubClient
from oda_hub.yaml_repository import YamlFileHubRepository

StagedEnv = tuple[
    OpenDataAgentGraph, YamlFileHubRepository, MagicMock, JsonlFileTracingAdapter
]


@pytest.fixture
def staged_env(tmp_path: Path, seeded_env: tuple[Path, Path]) -> StagedEnv:
    pool_dir, warehouse_db = seeded_env
    runtime_db = tmp_path / "oda_runtime.db"
    tracer = JsonlFileTracingAdapter(tmp_path / "oda_traces.jsonl")

    repo = YamlFileHubRepository(pool_dir)
    hub_client = InProcessHubClient(repo)
    query_port = SqliteQueryAdapter(warehouse_db)
    bi_port = MagicMock(wraps=MockBIAdapter())
    runtime_store = SqliteRuntimeStore(runtime_db)
    checkpointer = SqliteCheckpointSaver(runtime_db)

    graph = OpenDataAgentGraph(
        hub_client=hub_client,
        query_port=query_port,
        bi_port=bi_port,
        runtime_store=runtime_store,
        checkpointer=checkpointer,
        tracing_adapter=tracer,
    )
    return graph, repo, bi_port, tracer


def test_staged_path_c_fail_fast_on_metric_reject(
    staged_env: StagedEnv,
) -> None:
    """In staged mode, rejecting Stage 1 (metric) never drafts DDL or BI (Fail-Fast)."""
    graph, repo, bi_port, _tracer = staged_env
    cfg: dict[str, Any] = {"configurable": {"thread_id": "t_staged_fail_fast"}}

    # Trigger Path C (unregistered metric + publish intent) in staged mode
    r1 = graph.graph.invoke(
        {
            "session_id": "s_staged_1",
            "thread_id": "t_staged_fail_fast",
            "user_id": "u_analyst",
            "user_role": "user",
            "raw_query": "帮我注册新指标退款率并建加工表统计华东各品类退款率",
            "approval_mode": "staged",
        },
        config=cfg,
    )
    interrupts = r1.get("__interrupt__", [])
    assert interrupts, "Expected Stage 1 (metric_owner) interrupt"
    payload = interrupts[0].value
    assert payload["stage"] == "metric"
    assert payload["approver_domain"] == "metric_owner"
    # Fail-Fast: DDL and BI must NOT be drafted while Stage 1 is still pending
    assert not r1.get("draft_ddl")
    assert not r1.get("bi_draft")
    assert bi_port.create_draft_dashboard.call_count == 0

    # Metric owner rejects Stage 1 -> loops back to metric ONLY, still no DDL/BI
    r2 = graph.graph.invoke(
        Command(resume={"decision": "reject", "comment": "退款率口径需按金额计算"}),
        config=cfg,
    )
    interrupts2 = r2.get("__interrupt__", [])
    assert interrupts2, "Expected revised Stage 1 (metric_owner) interrupt"
    assert interrupts2[0].value["stage"] == "metric"
    assert interrupts2[0].value["approver_domain"] == "metric_owner"
    assert not r2.get("draft_ddl")
    assert bi_port.create_draft_dashboard.call_count == 0


def test_staged_path_c_full_loop_and_auto_execute(
    staged_env: StagedEnv,
) -> None:
    """Path C staged loop: Stage 1 approve -> Stage 2 reject & revise -> approve -> auto execute."""
    graph, _repo, _bi_port, tracer = staged_env
    cfg: dict[str, Any] = {"configurable": {"thread_id": "t_staged_full"}}

    # 1. Start Path C -> pauses at Stage 1 (metric_owner)
    r1 = graph.graph.invoke(
        {
            "session_id": "s_staged_2",
            "thread_id": "t_staged_full",
            "trace_id": "trace_staged_full",
            "user_id": "u_analyst",
            "user_role": "user",
            "raw_query": "帮我注册新指标退款率并建加工表查询结果",
            "approval_mode": "staged",
        },
        config=cfg,
    )
    assert r1["__interrupt__"][0].value["stage"] == "metric"
    assert r1["__interrupt__"][0].value["approver_domain"] == "metric_owner"

    # 2. Metric owner approves Stage 1 -> commits metric, advances to Stage 2 (data_eng_owner)
    r2 = graph.graph.invoke(Command(resume={"decision": "approve"}), config=cfg)
    assert r2["__interrupt__"][0].value["stage"] == "ddl_job"
    assert r2["__interrupt__"][0].value["approver_domain"] == "data_eng_owner"
    assert r2.get("committed_stages") == ["metric"]
    assert r2.get("draft_ddl")

    # 3. Data Eng rejects Stage 2 -> revises ONLY Stage 2 (Stage 1 NOT re-approved!)
    r3 = graph.graph.invoke(
        Command(resume={"decision": "reject", "comment": "请补充分区键 dt"}),
        config=cfg,
    )
    assert r3["__interrupt__"][0].value["stage"] == "ddl_job"
    assert r3["__interrupt__"][0].value["approver_domain"] == "data_eng_owner"
    assert r3.get("committed_stages") == ["metric"]

    # 4. Data Eng approves Stage 2 -> commits DDL/job AND chains into execute_and_deliver (出数)
    r4 = graph.graph.invoke(Command(resume={"decision": "approve"}), config=cfg)
    assert "__interrupt__" not in r4
    assert r4["status"] == "completed"
    assert r4.get("committed_stages") == ["metric", "ddl_job"]
    assert r4.get("query_result", {}).get("ok") is True
    assert r4["query_result"]["row_count"] > 0
    assert [step["node"] for step in r4.get("execution_trace", [])] == [
        "intake",
        "query_enhance",
        "context_match",
        "complexity_check",
        "compile_or_draft",
        "guardrails",
        "release_gate",
        "atomic_commit",
        "compile_or_draft",
        "guardrails",
        "release_gate",
        "compile_or_draft",
        "guardrails",
        "release_gate",
        "atomic_commit",
        "execute_and_deliver",
        "archive_memory",
    ]
    # Verify JSONL trace captured the interrupt pause spans as well
    log_entries = tracer.query_traces(trace_id="trace_staged_full")
    assert any(e["payload"].get("outcome") == "interrupted" for e in log_entries)


def test_inline_chart_without_external_bi(
    staged_env: StagedEnv,
) -> None:
    """User asking for a chart (not a BI dashboard) gets ECharts chart_spec with 0 BIPort calls."""
    graph, _repo, bi_port, _tracer = staged_env
    cfg: dict[str, Any] = {"configurable": {"thread_id": "t_inline_chart"}}

    res = graph.graph.invoke(
        {
            "session_id": "s_chart_1",
            "thread_id": "t_inline_chart",
            "user_id": "u_biz",
            "user_role": "user",
            "raw_query": "用柱状图展示各品类销售额",
        },
        config=cfg,
    )
    assert "__interrupt__" not in res
    assert res["status"] == "completed"
    assert res["deliverable_status"] == "inline_chart"
    assert bi_port.create_draft_dashboard.call_count == 0
    assert not res.get("bi_draft")
    chart = res.get("chart_spec", {})
    assert chart.get("library") == "echarts"
    assert chart.get("chart_type") == "bar"
    assert chart.get("x_field")
    assert chart.get("y_field")
    assert len(chart.get("series", [])) > 0


def test_staged_path_b_with_bi_stage_does_not_overwrite_published_bi(
    staged_env: StagedEnv,
) -> None:
    """Path B staged with BI starts at ddl_job, then bi, without overwriting published BI."""
    graph, _repo, bi_port, _tracer = staged_env
    cfg: dict[str, Any] = {"configurable": {"thread_id": "t_staged_path_b_bi"}}

    # Path B (public team BI dashboard by region) -> starts at Stage 2 (ddl_job)
    r1 = graph.graph.invoke(
        {
            "session_id": "s_staged_3",
            "thread_id": "t_staged_path_b_bi",
            "user_id": "u_analyst",
            "user_role": "user",
            "raw_query": "帮我按区域建一个团队公开的日报看板",
            "approval_mode": "staged",
        },
        config=cfg,
    )
    assert r1["__interrupt__"][0].value["stage"] == "ddl_job"
    assert r1["__interrupt__"][0].value["approver_domain"] == "data_eng_owner"

    # Approve Stage 2 -> advances to Stage 3 (bi_owner)
    r2 = graph.graph.invoke(Command(resume={"decision": "approve"}), config=cfg)
    assert r2["__interrupt__"][0].value["stage"] == "bi"
    assert r2["__interrupt__"][0].value["approver_domain"] == "bi_owner"

    # Approve Stage 3 -> publishes BI, chains into execute_and_deliver, does NOT re-create draft
    r3 = graph.graph.invoke(Command(resume={"decision": "approve"}), config=cfg)
    assert "__interrupt__" not in r3
    assert r3["status"] == "completed"
    assert r3["deliverable_status"] == "published"
    assert r3.get("committed_stages") == ["ddl_job", "bi"]
    assert bi_port.create_draft_dashboard.call_count == 1
    assert r3.get("bi_draft", {}).get("status") == "published"

