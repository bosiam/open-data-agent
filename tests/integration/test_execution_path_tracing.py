"""L3 Full-Path Execution Trajectory & Human-Readable Tracing Tests (6 Core Paths)."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from langgraph.types import Command
from oda_adapters.local_adapters import SqliteQueryAdapter
from oda_adapters.mock_adapters import JsonlFileTracingAdapter, MockBIAdapter
from oda_agent.graph import OpenDataAgentGraph
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_core.ports import TracingPort
from oda_hub.app import build_runtime, create_app
from oda_hub.in_process_client import InProcessHubClient
from oda_hub.yaml_repository import YamlFileHubRepository

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from seed_demo_warehouse import seed_demo_warehouse  # noqa: E402


def _make_traced_agent(
    tmp_path: Path,
) -> tuple[OpenDataAgentGraph, JsonlFileTracingAdapter]:
    pool_dir = tmp_path / "data_pool"
    shutil.copytree(REPO_ROOT / "data_pool", pool_dir)
    demo_db = seed_demo_warehouse(tmp_path / "demo_warehouse.db")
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


def test_path_1_standard_path_a_full_trajectory(tmp_path: Path) -> None:
    """Path A query follows exact 8-node trajectory with latency_ms & human-readable timeline."""
    agent, tracer = _make_traced_agent(tmp_path)
    out = agent.graph.invoke(
        {
            "session_id": "s_tr_1",
            "thread_id": "t_tr_1",
            "trace_id": "trace_path_a",
            "user_id": "u_dev",
            "user_role": "user",
            "raw_query": "查昨天 DAU",
        },
        config={"configurable": {"thread_id": "t_tr_1"}},
    )
    assert _nodes(out) == [
        "intake",
        "query_enhance",
        "context_match",
        "complexity_check",
        "compile_or_draft",
        "guardrails",
        "execute_and_deliver",
        "archive_memory",
    ]
    assert all(step["latency_ms"] >= 0.0 for step in out["execution_trace"])
    assert all(step["outcome"] == "ok" for step in out["execution_trace"])

    entries = tracer.query_traces(trace_id="trace_path_a")
    assert len(entries) >= 8
    timeline = JsonlFileTracingAdapter.format_trace_timeline(entries)
    assert "trace_path_a" in timeline
    assert "execute_and_deliver" in timeline
    assert "[OK" in timeline


def test_path_2_spark_sql_only_bypasses_execute_and_release_gate(tmp_path: Path) -> None:
    """Spark sql_only follows guardrails -> deliver_sql_only -> archive_memory."""
    agent, _ = _make_traced_agent(tmp_path)
    out = agent.graph.invoke(
        {
            "session_id": "s_tr_2",
            "thread_id": "t_tr_2",
            "user_id": "u_dev",
            "user_role": "user",
            "raw_query": "帮我写一个 Spark SQL 离线任务统计销售额，只输出SQL",
        },
        config={"configurable": {"thread_id": "t_tr_2"}},
    )
    path = _nodes(out)
    assert path == [
        "intake",
        "query_enhance",
        "context_match",
        "complexity_check",
        "compile_or_draft",
        "guardrails",
        "deliver_sql_only",
        "archive_memory",
    ]
    assert "execute_and_deliver" not in path
    assert "release_gate" not in path


def test_path_3_intake_plaintext_password_short_circuits(tmp_path: Path) -> None:
    """Plaintext password short-circuits immediately at intake -> blocked_refusal."""
    agent, _ = _make_traced_agent(tmp_path)
    out = agent.graph.invoke(
        {
            "session_id": "s_tr_3",
            "thread_id": "t_tr_3",
            "user_id": "u_dev",
            "user_role": "user",
            "raw_query": "连接 MySQL password:Secret123 查订单",
        },
        config={"configurable": {"thread_id": "t_tr_3"}},
    )
    assert _nodes(out) == ["intake", "blocked_refusal", "archive_memory"]
    assert out["execution_trace"][0]["outcome"] == "blocked"


def test_path_4_context_match_blacklist_short_circuits(tmp_path: Path) -> None:
    """Blacklisted table prefix short-circuits at context_match -> blocked_refusal."""
    agent, _ = _make_traced_agent(tmp_path)
    out = agent.graph.invoke(
        {
            "session_id": "s_tr_4",
            "thread_id": "t_tr_4",
            "user_id": "u_dev",
            "user_role": "user",
            "raw_query": "查 ods_raw.user_orders 全量数据",
        },
        config={"configurable": {"thread_id": "t_tr_4"}},
    )
    assert _nodes(out) == [
        "intake",
        "query_enhance",
        "context_match",
        "blocked_refusal",
        "archive_memory",
    ]


def test_path_5_complexity_check_oltp_short_circuits(tmp_path: Path) -> None:
    """OLTP allow_direct_query=False short-circuits at complexity_check -> blocked_refusal."""
    agent, _ = _make_traced_agent(tmp_path)
    out = agent.graph.invoke(
        {
            "session_id": "s_tr_5",
            "thread_id": "t_tr_5",
            "user_id": "u_dev",
            "user_role": "user",
            "raw_query": "直接连业务 MySQL 查订单汇总",
        },
        config={"configurable": {"thread_id": "t_tr_5"}},
    )
    assert _nodes(out) == [
        "intake",
        "query_enhance",
        "context_match",
        "complexity_check",
        "blocked_refusal",
        "archive_memory",
    ]


def test_path_6_staged_loop_reject_revise_and_auto_execute_trajectory(tmp_path: Path) -> None:
    """Staged Path C records interrupt pauses and full loop trajectory across resumes."""
    agent, tracer = _make_traced_agent(tmp_path)
    cfg = {"configurable": {"thread_id": "t_tr_6"}}

    agent.graph.invoke(
        {
            "session_id": "s_tr_6",
            "thread_id": "t_tr_6",
            "trace_id": "trace_staged_6",
            "user_id": "u_analyst",
            "user_role": "user",
            "raw_query": "帮我注册新指标退款率并建加工表查询结果",
            "approval_mode": "staged",
        },
        config=cfg,
    )
    # Reject Stage 1 -> approve Stage 1 -> approve Stage 2 -> auto-execute
    agent.graph.invoke(Command(resume={"decision": "reject", "comment": "改按金额"}), config=cfg)
    agent.graph.invoke(Command(resume={"decision": "approve"}), config=cfg)
    final = agent.graph.invoke(Command(resume={"decision": "approve"}), config=cfg)

    path = _nodes(final)
    assert path == [
        "intake",
        "query_enhance",
        "context_match",
        "complexity_check",
        "compile_or_draft",
        "guardrails",
        "release_gate",
        "compile_or_draft",
        "guardrails",
        "release_gate",
        "atomic_commit",
        "compile_or_draft",
        "guardrails",
        "release_gate",
        "atomic_commit",
        "execute_and_deliver",
        "archive_memory",
    ]
    # Verify JSONL trace captured the interrupt pause spans as well
    log_entries = tracer.query_traces(trace_id="trace_staged_6")
    assert any(e["payload"].get("outcome") == "interrupted" for e in log_entries)


def test_fastapi_chat_and_admin_traces_endpoint(tmp_path: Path) -> None:
    """FastAPI /api/chat returns execution_path and /api/admin/traces renders timeline."""
    pool_dir = tmp_path / "data_pool"
    shutil.copytree(REPO_ROOT / "data_pool", pool_dir)
    demo_db = seed_demo_warehouse(tmp_path / "demo_warehouse.db")
    runtime = build_runtime(
        data_pool_dir=pool_dir,
        warehouse_db_path=demo_db,
        runtime_db_path=tmp_path / "oda_runtime.db",
        trace_log_path=tmp_path / "oda_traces.jsonl",
        enable_llm=False,
    )
    client = TestClient(create_app(runtime))
    resp = client.post("/api/chat", json={"query": "查昨天 DAU", "session_id": "s_api_tr"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["trace_id"].startswith("trace_")
    assert body["execution_path"] == [
        "intake",
        "query_enhance",
        "context_match",
        "complexity_check",
        "compile_or_draft",
        "guardrails",
        "execute_and_deliver",
        "archive_memory",
    ]

    tr_resp = client.get("/api/admin/traces", params={"trace_id": body["trace_id"]})
    assert tr_resp.status_code == 200
    tr_body = tr_resp.json()
    assert tr_body["count"] == len(body["execution_path"])
    assert [e["node"] for e in tr_body["entries"]] == body["execution_path"]
    assert all(str(e["payload"].get("summary", "")).strip() for e in tr_body["entries"])
    assert body["trace_id"] in tr_body["timeline"]


def test_path_7_meta_qa_inventory_bypasses_sql_and_warehouse(tmp_path: Path) -> None:
    """META_QA queries list active catalog metadata directly without running SQL."""
    agent, _ = _make_traced_agent(tmp_path)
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


def test_path_8_chitchat_short_circuits_without_db_or_catalog(tmp_path: Path) -> None:
    """Greetings and capability questions short-circuit at intake without SQL or catalog recall."""
    agent, _ = _make_traced_agent(tmp_path)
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
