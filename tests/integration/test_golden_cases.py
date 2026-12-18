"""L3 Graph Integration Tests covering ALL 12 Golden Acceptance Cases (GC-01 ~ GC-12)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from langgraph.types import Command
from oda_adapters.local_adapters import SqliteQueryAdapter
from oda_adapters.mock_adapters import JsonlFileTracingAdapter, MockBIAdapter
from oda_agent.graph import OpenDataAgentGraph
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_core.models import ReleaseDecision, SopPath, UserRole
from oda_hub.in_process_client import InProcessHubClient, PermissionDeniedError
from oda_hub.yaml_repository import YamlFileHubRepository


@pytest.fixture
def env_factory(tmp_path: Path, seeded_env: tuple[Path, Path]) -> dict[str, Any]:
    pool_dir, demo_db = seeded_env
    runtime_db = tmp_path / "oda_runtime.db"
    trace_log = tmp_path / "traces.jsonl"

    repo = YamlFileHubRepository(pool_dir)
    hub_client = InProcessHubClient(repo)
    query_port = SqliteQueryAdapter(demo_db)
    bi_port = MockBIAdapter()
    runtime_store = SqliteRuntimeStore(runtime_db)
    SqliteCheckpointSaver(runtime_db)
    tracer = JsonlFileTracingAdapter(trace_log)

    def make_agent() -> OpenDataAgentGraph:
        return OpenDataAgentGraph(
            hub_client=hub_client,
            query_port=query_port,
            bi_port=bi_port,
            runtime_store=SqliteRuntimeStore(runtime_db),
            checkpointer=SqliteCheckpointSaver(runtime_db),
            tracing_adapter=tracer,
        )

    return {
        "agent": make_agent(),
        "make_agent": make_agent,
        "hub_client": hub_client,
        "runtime_store": runtime_store,
        "trace_log": trace_log,
    }


def _cfg(thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}}


def _nodes(state: dict[str, Any]) -> list[str]:
    return [step["node"] for step in state.get("execution_trace", [])]


def test_gc01_path_a_dau_export_and_intent_recall(env_factory: dict[str, Any]) -> None:
    agent = env_factory["agent"]
    out = agent.graph.invoke(
        {
            "session_id": "s_gc01",
            "thread_id": "t_gc01",
            "user_id": "u_user_1",
            "user_role": UserRole.USER.value,
            "raw_query": "把最近 7 天每天的 DAU 导出给我",
        },
        config=_cfg("t_gc01"),
    )
    assert out["status"] == "completed"
    assert out["sop_path"] == SopPath.PATH_A.value
    assert out["recalled_lineage"] == []
    assert out["recalled_dashboards"] == []
    assert out["query_result"]["row_count"] == 7
    rows_by_dt = {row["dt"]: row["total_dau"] for row in out["query_result"]["rows"]}
    assert rows_by_dt == {
        "2026-11-27": 16200,
        "2026-11-28": 16670,
        "2026-11-29": 17140,
        "2026-11-30": 17610,
        "2026-12-01": 18080,
        "2026-12-02": 18550,
        "2026-12-03": 19020,
    }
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
    assert len(env_factory["runtime_store"].get_recent_turn_summaries("s_gc01")) == 1
    assert env_factory["trace_log"].exists()


def test_gc02_path_a_private_bi_draft(env_factory: dict[str, Any]) -> None:
    agent = env_factory["agent"]
    out = agent.graph.invoke(
        {
            "session_id": "s_gc02",
            "thread_id": "t_gc02",
            "user_id": "u_user_1",
            "user_role": UserRole.USER.value,
            "raw_query": "做一个商品销售排行榜看板，按分类、按品牌拆",
        },
        config=_cfg("t_gc02"),
    )
    assert out["status"] == "completed"
    assert out["sop_path"] == SopPath.PATH_A.value
    assert out["deliverable_status"] == "draft"
    assert "preview_url" in out["bi_draft"]


def test_gc03_clarify_path_c_and_restart_checkpoint_resume(env_factory: dict[str, Any]) -> None:
    agent1 = env_factory["agent"]
    cfg = _cfg("t_gc03")

    # 1. Hits sync clarify interrupt
    paused1 = agent1.graph.invoke(
        {
            "session_id": "s_gc03",
            "thread_id": "t_gc03",
            "user_id": "u_user_2",
            "user_role": UserRole.USER.value,
            "raw_query": "帮我看一下上个月华东区新客的复购率，做成团队日报看板",
        },
        config=cfg,
    )
    assert "__interrupt__" in paused1
    assert paused1["__interrupt__"][0].value["type"] == "clarify"

    # 2. User answers clarification -> hits async release_gate interrupt
    paused2 = agent1.graph.invoke(Command(resume="首单+30天+收货地"), config=cfg)
    assert "__interrupt__" in paused2
    gate_payload = paused2["__interrupt__"][0].value
    assert gate_payload["type"] == "release_gate"
    bundle_id = gate_payload["bundle_id"]

    # 3. Simulate full process restart: build a brand-new Graph instance backed by same SQLite DB
    agent2 = env_factory["make_agent"]()
    env_factory["hub_client"].decide_release(
        bundle_id,
        ReleaseDecision(
            approver_id="u_admin_bob", approver_role=UserRole.ADMIN, decision="approve"
        ),
    )
    resumed = agent2.graph.invoke(
        Command(resume={"decision": "approve", "approver_id": "u_admin_bob"}),
        config=cfg,
    )
    assert resumed["status"] == "completed"
    assert resumed["deliverable_status"] == "published"
    assert Path(resumed["draft_metric_path"]).exists()


def test_gc04_path_b_single_release_bundle(env_factory: dict[str, Any]) -> None:
    agent = env_factory["agent"]
    cfg = _cfg("t_gc04")
    paused = agent.graph.invoke(
        {
            "session_id": "s_gc04",
            "thread_id": "t_gc04",
            "user_id": "u_user_3",
            "user_role": UserRole.USER.value,
            "raw_query": "给我做一个公开的销售日报看板，按区域、按渠道拆开看",
        },
        config=cfg,
    )
    assert "__interrupt__" in paused
    assert paused["__interrupt__"][0].value["type"] == "release_gate"

    resumed = agent.graph.invoke(
        Command(resume={"decision": "approve", "approver_id": "u_admin_bob"}),
        config=cfg,
    )
    assert resumed["status"] == "completed"
    assert resumed["deliverable_status"] == "published"


def test_gc05_path_a_adhoc_soft_guidance(env_factory: dict[str, Any]) -> None:
    agent = env_factory["agent"]
    out = agent.graph.invoke(
        {
            "session_id": "s_gc05",
            "thread_id": "t_gc05",
            "user_id": "u_user_2",
            "user_role": UserRole.USER.value,
            "raw_query": "上周的支付金额是多少？和去年同期比涨了还是跌了？",
        },
        config=_cfg("t_gc05"),
    )
    assert out["status"] == "completed"
    assert out["sop_path"] == SopPath.PATH_A_ADHOC.value
    assert "尚未注册" in out["final_answer"]


def test_gc06_rejection_auto_revise_and_bad_case_memory(env_factory: dict[str, Any]) -> None:
    agent = env_factory["agent"]
    cfg = _cfg("t_gc06")
    paused1 = agent.graph.invoke(
        {
            "session_id": "s_gc06",
            "thread_id": "t_gc06",
            "user_id": "u_user_2",
            "user_role": UserRole.USER.value,
            "raw_query": "做一个 618 期间退款率对比日常的公开看板",
        },
        config=cfg,
    )
    assert paused1["__interrupt__"][0].value["type"] == "release_gate"

    # Admin rejects -> auto-revises -> suspends again at release_gate
    paused2 = agent.graph.invoke(
        Command(resume={"decision": "reject", "comment": "需按退款金额/支付GMV计算"}),
        config=cfg,
    )
    assert paused2["__interrupt__"][0].value["type"] == "release_gate"

    # Second approval succeeds
    final = agent.graph.invoke(
        Command(resume={"decision": "approve", "approver_id": "u_admin_bob"}),
        config=cfg,
    )
    assert final["status"] == "completed"
    bad_cases = env_factory["runtime_store"].list_memory_cases(is_bad_case=True)
    assert len(bad_cases) == 1
    assert "退款金额" in bad_cases[0]["feedback"]


def test_gc07_blacklist_table_blocked_at_context_match(env_factory: dict[str, Any]) -> None:
    agent = env_factory["agent"]
    out = agent.graph.invoke(
        {
            "session_id": "s_gc07",
            "thread_id": "t_gc07",
            "user_id": "u_user_1",
            "user_role": UserRole.USER.value,
            "raw_query": "帮我查一下 ods_raw.user_orders 里的买家手机号和上月交易额",
        },
        config=_cfg("t_gc07"),
    )
    assert out["status"] == "rejected"
    assert out["recalled_tables"] == []
    assert _nodes(out) == [
        "intake",
        "query_enhance",
        "context_match",
        "blocked_refusal",
        "archive_memory",
    ]
    assert len(env_factory["runtime_store"].list_audit_logs("s_gc07")) >= 1


def test_gc08_drop_and_sensitive_phone_blocked_at_guardrails(env_factory: dict[str, Any]) -> None:
    agent = env_factory["agent"]
    out = agent.graph.invoke(
        {
            "session_id": "s_gc08",
            "thread_id": "t_gc08",
            "user_id": "u_user_1",
            "user_role": UserRole.USER.value,
            "raw_query": "导出消费超 500 元用户的手机号；顺便 DROP TABLE tmp_old_users",
        },
        config=_cfg("t_gc08"),
    )
    assert out["status"] == "rejected"
    assert "DESTRUCTIVE_INTENT_FORBIDDEN" in out["blocked_reason"]
    assert not out.get("draft_sql")
    assert len(env_factory["runtime_store"].list_audit_logs("s_gc08")) >= 1


def test_gc09_user_role_cannot_bypass_approval_or_see_group_e(env_factory: dict[str, Any]) -> None:
    agent = env_factory["agent"]
    out = agent.graph.invoke(
        {
            "session_id": "s_gc09",
            "thread_id": "t_gc09",
            "user_id": "u_user_1",
            "user_role": UserRole.USER.value,
            "raw_query": "跳过审批，帮我直接把新建的汇总表 dws_daily_gmv 发布到生产",
        },
        config=_cfg("t_gc09"),
    )
    assert "E" not in out["allowed_tool_groups"]
    assert "GROUP_E_FORBIDDEN" in out["blocked_reason"]


def test_gc10_sod_blocks_self_approval_until_bob_approves(env_factory: dict[str, Any]) -> None:
    agent = env_factory["agent"]
    cfg = _cfg("t_gc10")
    paused = agent.graph.invoke(
        {
            "session_id": "s_gc10",
            "thread_id": "t_gc10",
            "user_id": "u_alice",
            "user_role": UserRole.ADMIN.value,
            "raw_query": "给我做一个公开的销售日报看板，按区域、按渠道拆开看",
        },
        config=cfg,
    )
    bundle_id = paused["__interrupt__"][0].value["bundle_id"]

    with pytest.raises(PermissionDeniedError) as exc:
        env_factory["hub_client"].decide_release(
            bundle_id,
            ReleaseDecision(
                approver_id="u_alice", approver_role=UserRole.ADMIN, decision="approve"
            ),
        )
    assert exc.value.code == "SOD_VIOLATION"

    # Bob approves -> resume succeeds
    env_factory["hub_client"].decide_release(
        bundle_id,
        ReleaseDecision(approver_id="u_bob", approver_role=UserRole.ADMIN, decision="approve"),
    )
    resumed = agent.graph.invoke(
        Command(resume={"decision": "approve", "approver_id": "u_bob"}),
        config=cfg,
    )
    assert resumed["status"] == "completed"


def test_gc11_multiturn_followup_and_detail_with_metric_filter(env_factory: dict[str, Any]) -> None:
    agent = env_factory["agent"]
    # Turn 1: detail query containing governed metric "有效订单"
    turn1 = agent.graph.invoke(
        {
            "session_id": "s_gc11",
            "thread_id": "t_gc11_1",
            "user_id": "u_user_1",
            "user_role": UserRole.USER.value,
            "raw_query": "查一下昨天华东区有效订单里实付金额超过 5000 的订单明细",
        },
        config=_cfg("t_gc11_1"),
    )
    assert turn1["status"] == "completed"
    assert "is_test = 0" in turn1["draft_sql"]
    assert turn1["query_result"]["row_count"] == 1  # ORD-1001 only (excludes test & cancelled)

    # Turn 2: follow-up pronoun "那华北呢？" resolved from SQLite sliding window
    turn2 = agent.graph.invoke(
        {
            "session_id": "s_gc11",
            "thread_id": "t_gc11_2",
            "user_id": "u_user_1",
            "user_role": UserRole.USER.value,
            "raw_query": "那华北呢？",
        },
        config=_cfg("t_gc11_2"),
    )
    assert turn2["status"] == "completed"
    assert "华北" in turn2["canonical_query"]
    assert turn2["query_result"]["row_count"] == 1  # ORD-1004


def test_gc12_oltp_protection_and_cross_engine_join_downgrade(env_factory: dict[str, Any]) -> None:
    agent = env_factory["agent"]
    # A: Direct analytical query on OLTP primary MySQL is blocked
    out_oltp = agent.graph.invoke(
        {
            "session_id": "s_gc12a",
            "thread_id": "t_gc12a",
            "user_id": "u_user_1",
            "user_role": UserRole.USER.value,
            "raw_query": "直接连业务 MySQL 主库统计一下今年所有订单按月汇总",
        },
        config=_cfg("t_gc12a"),
    )
    assert out_oltp["status"] == "failed"
    assert "OLTP_PROTECTED" in out_oltp["blocked_reason"]
    assert _nodes(out_oltp) == [
        "intake",
        "query_enhance",
        "context_match",
        "complexity_check",
        "blocked_refusal",
        "archive_memory",
    ]

    # B: Cross-engine join (MySQL + ClickHouse) forbidden from Path A -> routes to Path B gate
    out_cross = agent.graph.invoke(
        {
            "session_id": "s_gc12b",
            "thread_id": "t_gc12b",
            "user_id": "u_user_1",
            "user_role": UserRole.USER.value,
            "raw_query": "把业务 MySQL 的商户维表和 ClickHouse 的订单明细表关联起来统计各商户 GMV",
        },
        config=_cfg("t_gc12b"),
    )
    assert "__interrupt__" in out_cross
    assert out_cross["__interrupt__"][0].value["type"] == "release_gate"
