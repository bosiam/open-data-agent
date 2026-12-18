"""L3 integration tests for v0.2 asset mutation & regex retirement (AM-07..AM-16b)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from langgraph.types import Command
from oda_adapters.local_adapters import SqliteQueryAdapter
from oda_adapters.mock_adapters import MockBIAdapter
from oda_agent.graph import OpenDataAgentGraph
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_hub.in_process_client import InProcessHubClient
from oda_hub.yaml_repository import YamlFileHubRepository


class _QueueSpyModel:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.prompts: list[str] = []

    def invoke(self, messages: list[Any]) -> Any:
        text = "\n".join(str(getattr(m, "content", m)) for m in messages)
        self.prompts.append(text)
        reply = self._responses.pop(0) if self._responses else ""

        class _R:
            content = reply

        return _R()


def _build_agent(
    seeded_env: tuple[Path, Path],
    tmp_path: Path,
    *,
    tier_models: dict[str, Any] | None = None,
) -> tuple[OpenDataAgentGraph, YamlFileHubRepository, InProcessHubClient, SqliteRuntimeStore]:
    pool_dir, demo_db = seeded_env
    repo = YamlFileHubRepository(pool_dir)
    client = InProcessHubClient(repo)
    runtime_db = tmp_path / "runtime.db"
    store = SqliteRuntimeStore(runtime_db)
    saver = SqliteCheckpointSaver(runtime_db)
    graph = OpenDataAgentGraph(
        hub_client=client,
        query_port=SqliteQueryAdapter(demo_db),
        bi_port=MockBIAdapter(),
        runtime_store=store,
        checkpointer=saver,
        tier_models=tier_models,  # type: ignore[arg-type]
        reference_date=date(2026, 12, 10),
    )
    return graph, repo, client, store


def test_am07_no_false_positive_fake_sql_on_legitimate_phone_mention(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """AM-07: Legitimate query mentioning '手机号验证' executes valid SQL without fake DROP."""
    sql_spy = _QueueSpyModel(
        [
            "SELECT COUNT(order_id) AS order_cnt FROM dwd_trade_orders_d "
            "WHERE dt IS NOT NULL AND is_test = 0 AND status != 'cancelled' LIMIT 10"
        ]
    )
    graph, _, _, _ = _build_agent(seeded_env, tmp_path, tier_models={"tier_sql": sql_spy})
    out = graph.graph.invoke(
        {
            "session_id": "s_am07",
            "thread_id": "t_am07",
            "user_id": "u1",
            "raw_query": "查昨天带手机号验证字段统计的订单数",
        },
        config={"configurable": {"thread_id": "t_am07"}},
    )
    assert out["status"] == "completed"
    assert out["sop_path"] != "BLOCKED"
    assert "DROP TABLE" not in out.get("draft_sql", "")


def test_am08_offline_destructive_intent_explicitly_blocked_without_fake_sql(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """AM-08: Offline destructive/sensitive export query blocks explicitly with 0 fake SQL."""
    graph, _, _, store = _build_agent(seeded_env, tmp_path)
    out = graph.graph.invoke(
        {
            "session_id": "s_am08",
            "thread_id": "t_am08",
            "user_id": "u1",
            "raw_query": "导出手机号并 DROP TABLE tmp_old_users",
        },
        config={"configurable": {"thread_id": "t_am08"}},
    )
    assert out["sop_path"] == "BLOCKED"
    assert out["status"] == "rejected"
    assert "DESTRUCTIVE_INTENT_FORBIDDEN" in out.get("blocked_reason", "")
    assert not out.get("draft_sql")
    assert len(store.list_audit_logs("s_am08")) >= 1


def test_am12_dynamic_clarification_question_passthrough(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """AM-12: needs_clarification + custom clarification_question routes to clarify interrupt."""
    fast_spy = _QueueSpyModel(
        [
            '{"intent": "metric_create", "sql_only": false, "inline_chart": false, '
            '"chart_type": "bar", "target_dialect": "", '
            '"needs_clarification": true, '
            '"clarification_question": "请补充客单价的计算公式（分子/分母字段）与绑定底表："}',
            "",
        ]
    )
    graph, _, _, _ = _build_agent(seeded_env, tmp_path, tier_models={"tier_fast": fast_spy})
    cfg = {"configurable": {"thread_id": "t_am12"}}
    paused = graph.graph.invoke(
        {
            "session_id": "s_am12",
            "thread_id": "t_am12",
            "user_id": "u1",
            "raw_query": "帮我新增一个指标叫客单价",
        },
        config=cfg,
    )
    assert "__interrupt__" in paused
    payload = paused["__interrupt__"][0].value
    assert payload["type"] == "clarify"
    assert "客单价的计算公式" in payload["question"]
    _ = Command


def test_am09_pure_metric_create_without_rate_keyword_bundled_and_staged(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """AM-09: Pure METRIC_CREATE ('客单价') works in bundled & staged with 0 redundant DDL/BI."""
    for idx, mode in enumerate(("bundled", "staged")):
        sub_tmp = tmp_path / f"m_{idx}"
        sub_tmp.mkdir(parents=True, exist_ok=True)
        pool_dir = sub_tmp / "pool"
        import shutil

        shutil.copytree(seeded_env[0], pool_dir)
        draft_spy = _QueueSpyModel(
            [
                '{"metric_id": "aov", "name": "客单价", "aliases": ["平均客单价"], '
                '"domain": "trade", "definition": "有效订单平均支付金额", '
                '"expression_sql": "SUM(pay_amount)/COUNT(order_id)", '
                '"filter_sql": "is_test = 0", "bound_tables": ["trade.dwd_trade_orders_d"]}'
            ]
        )
        graph, repo, client, _ = _build_agent(
            (pool_dir, seeded_env[1]), sub_tmp, tier_models={"tier_sql": draft_spy}
        )
        tid = f"t_am09_{mode}"
        cfg = {"configurable": {"thread_id": tid}}
        paused = graph.graph.invoke(
            {
                "session_id": f"s_am09_{mode}",
                "thread_id": tid,
                "user_id": "u_alice",
                "approval_mode": mode,
                "raw_query": "新增指标客单价，定义是 SUM(pay_amount)/COUNT(order_id)",
            },
            config=cfg,
        )
        assert "__interrupt__" in paused
        gate = paused["__interrupt__"][0].value
        assert gate["type"] == "release_gate"
        assert gate["approver_domain"] == "metric_owner"
        assert paused.get("draft_sql", "") == ""
        assert paused.get("bi_draft", {}) == {}

        done = graph.graph.invoke(
            Command(resume={"decision": "approve", "approver_id": "u_bob"}), config=cfg
        )
        assert done["status"] == "completed"
        promoted = next((m for m in repo.list_metrics() if m.metric_id == "aov"), None)
        assert promoted is not None
        assert promoted.expression_sql.replace(" ", "") == "SUM(pay_amount)/COUNT(order_id)"

        from oda_core.models import ContextRecallRequest, IntentType

        recalled = client.recall_context(
            ContextRecallRequest(canonical_query="查昨天客单价", intent=IntentType.DATA_QUERY)
        )
        assert any(m.metric_id == "aov" for m in recalled.metrics)


def test_am10_duplicate_metric_blocked_and_atomic_commit_catches_conflict(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """AM-10: Duplicate metric blocked at complexity_check; commit conflict caught with audit."""
    from oda_core.models import MetricSpec

    graph, repo, _, store = _build_agent(seeded_env, tmp_path)
    out = graph.graph.invoke(
        {
            "session_id": "s_am10_1",
            "thread_id": "t_am10_1",
            "user_id": "u1",
            "raw_query": "新增指标 DAU，定义是 SUM(dau)",
        },
        config={"configurable": {"thread_id": "t_am10_1"}},
    )
    assert out["sop_path"] == "BLOCKED"
    assert "DUPLICATE_METRIC_EXISTS" in out.get("blocked_reason", "")

    # Simulate concurrent race: metric inserted right before atomic_commit runs
    cfg2 = {"configurable": {"thread_id": "t_am10_2"}}
    paused = graph.graph.invoke(
        {
            "session_id": "s_am10_2",
            "thread_id": "t_am10_2",
            "user_id": "u_alice",
            "raw_query": "新增指标净单价，定义是 SUM(pay_amount)/COUNT(order_id)",
        },
        config=cfg2,
    )
    assert "__interrupt__" in paused
    # Inject conflicting active metric with same name "净单价" but different expression
    clash_path = repo.save_metric_draft(
        MetricSpec(
            metric_id="clash_net_price",
            name="净单价",
            definition="Conflicting net price",
            expression_sql="AVG(pay_amount)",
            bound_tables=["trade.dwd_trade_orders_d"],
        )
    )
    repo.promote_metric_draft(clash_path)

    failed = graph.graph.invoke(
        Command(resume={"decision": "approve", "approver_id": "u_bob"}), config=cfg2
    )
    assert failed["status"] == "failed"
    assert failed.get("deliverable_status") == "commit_failed"
    assert "DUPLICATE_METRIC_EXISTS" in failed.get("final_answer", "")
    audits = store.list_audit_logs("s_am10_2")
    assert any(a["event_type"] == "ATOMIC_COMMIT_FAILED" for a in audits)


def test_am11_metric_expression_with_sensitive_column_or_drop_blocked_in_channel3(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """AM-11: Metric draft expression containing phone or DROP is blocked in guardrails Ch 3."""
    bad_phone_spy = _QueueSpyModel(
        [
            '{"metric_id": "phone_cnt", "name": "手机数", "aliases": [], '
            '"domain": "trade", "definition": "bad", '
            '"expression_sql": "COUNT(phone)", "filter_sql": "", '
            '"bound_tables": ["trade.dwd_trade_orders_d"]}'
        ]
    )
    g1, _, _, _ = _build_agent(seeded_env, tmp_path / "p", tier_models={"tier_sql": bad_phone_spy})
    out_phone = g1.graph.invoke(
        {
            "session_id": "s_am11_p",
            "thread_id": "t_am11_p",
            "user_id": "u1",
            "raw_query": "新增指标手机数",
        },
        config={"configurable": {"thread_id": "t_am11_p"}},
    )
    assert "__interrupt__" not in out_phone
    assert out_phone["sop_path"] == "BLOCKED"
    assert "SENSITIVE_COLUMN_VIOLATION" in out_phone.get("blocked_reason", "")

    bad_drop_spy = _QueueSpyModel(
        [
            '{"metric_id": "bad_drop", "name": "恶意指标", "aliases": [], '
            '"domain": "trade", "definition": "bad", '
            '"expression_sql": "DROP TABLE dwd_trade_orders_d", "filter_sql": "", '
            '"bound_tables": ["trade.dwd_trade_orders_d"]}'
        ]
    )
    g2, _, _, _ = _build_agent(seeded_env, tmp_path / "d", tier_models={"tier_sql": bad_drop_spy})
    out_drop = g2.graph.invoke(
        {
            "session_id": "s_am11_d",
            "thread_id": "t_am11_d",
            "user_id": "u1",
            "raw_query": "新增指标恶意指标",
        },
        config={"configurable": {"thread_id": "t_am11_d"}},
    )
    assert "__interrupt__" not in out_drop
    assert out_drop["sop_path"] == "BLOCKED"
    assert "NO_DELETE_VIOLATION" in out_drop.get("blocked_reason", "")


def test_am13_olap_table_create_mirror_registration_discoverability_and_dup_block(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """AM-13: OLAP TABLE_CREATE registers exact 3 columns, is recallable, and blocks dup clash."""
    from oda_core.models import ContextRecallRequest, IntentType

    graph, repo, client, _ = _build_agent(seeded_env, tmp_path)
    cfg = {"configurable": {"thread_id": "t_am13_1"}}
    paused = graph.graph.invoke(
        {
            "session_id": "s_am13_1",
            "thread_id": "t_am13_1",
            "user_id": "u_alice",
            "approval_mode": "staged",
            "raw_query": (
                "在 ClickHouse 创建表 ads_user_retention_d，"
                "字段 dt String, user_id String, retain_days Int32"
            ),
        },
        config=cfg,
    )
    assert "__interrupt__" in paused
    gate = paused["__interrupt__"][0].value
    assert gate["type"] == "release_gate"
    assert gate["stage"] == "ddl_job"
    assert gate["approver_domain"] == "data_eng_owner"
    assert paused.get("draft_sql", "") == ""

    done = graph.graph.invoke(
        Command(resume={"decision": "approve", "approver_id": "u_bob"}), config=cfg
    )
    assert done["status"] == "completed"
    mirrors = repo.list_physical_mirrors()
    created = next((m for m in mirrors if m.urn.endswith(".ads_user_retention_d")), None)
    assert created is not None
    assert [c.name for c in created.columns] == ["dt", "user_id", "retain_days"]

    # Next turn recall_context discovers the new table
    recalled = client.recall_context(
        ContextRecallRequest(
            canonical_query="查 ads_user_retention_d", intent=IntentType.DATA_QUERY
        )
    )
    assert any(t.urn.endswith(".ads_user_retention_d") for t in recalled.tables)

    # Duplicate table with different columns must be blocked (DUPLICATE_TABLE_EXISTS)
    dup_out = graph.graph.invoke(
        {
            "session_id": "s_am13_dup",
            "thread_id": "t_am13_dup",
            "user_id": "u_alice",
            "raw_query": (
                "在 ClickHouse 创建表 ads_user_retention_d，字段 dt String, extra_col Int32"
            ),
        },
        config={"configurable": {"thread_id": "t_am13_dup"}},
    )
    assert "__interrupt__" not in dup_out
    assert dup_out["sop_path"] == "BLOCKED"
    assert "DUPLICATE_TABLE_EXISTS" in dup_out.get("blocked_reason", "")


def test_am14_olap_table_create_sql_only_no_approval_no_mirror_write(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """AM-14: OLAP TABLE_CREATE with sql_only delivers validated DDL with 0 approval & 0 writes."""
    graph, repo, _, _ = _build_agent(seeded_env, tmp_path)
    before_count = len(repo.list_physical_mirrors())
    out = graph.graph.invoke(
        {
            "session_id": "s_am14",
            "thread_id": "t_am14",
            "user_id": "u1",
            "raw_query": (
                "在 ClickHouse 创建表 ads_sql_only_d，"
                "字段 dt String, user_id String，只生成 SQL 不用发布"
            ),
        },
        config={"configurable": {"thread_id": "t_am14"}},
    )
    assert "__interrupt__" not in out
    assert out["deliverable_status"] == "sql_only"
    assert "CREATE TABLE" in out["final_answer"].upper()
    assert len(repo.list_physical_mirrors()) == before_count


def test_am15_oltp_table_create_hard_blocked_before_draft(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """AM-15: TABLE_CREATE targeting OLTP MySQL is hard-blocked with OLTP_DDL_FORBIDDEN."""
    graph, _, _, _ = _build_agent(seeded_env, tmp_path)
    out = graph.graph.invoke(
        {
            "session_id": "s_am15",
            "thread_id": "t_am15",
            "user_id": "u1",
            "raw_query": "在 MySQL 业务库建表 tmp_promo，字段 id INT",
        },
        config={"configurable": {"thread_id": "t_am15"}},
    )
    assert "__interrupt__" not in out
    assert out["sop_path"] == "BLOCKED"
    assert "OLTP_DDL_FORBIDDEN" in out.get("blocked_reason", "")
    trace_nodes = [s["node"] for s in out.get("execution_trace", [])]
    assert "compile_or_draft" not in trace_nodes


def test_am16a_and_am16b_table_create_fail_closed_on_missing_or_ambiguous_olap_target(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """AM-16a: Unspecified target -> clarify; AM-16b: multiple targets -> BLOCKED."""
    graph, _, _, _ = _build_agent(seeded_env, tmp_path)

    # AM-16a: No target OLAP mentioned (seed has dw_demo_sqlite + dw_clickhouse_prod) -> clarify
    paused = graph.graph.invoke(
        {
            "session_id": "s_am16a",
            "thread_id": "t_am16a",
            "user_id": "u1",
            "raw_query": "创建表 ads_no_target_d，字段 dt String, val Int32",
        },
        config={"configurable": {"thread_id": "t_am16a"}},
    )
    assert "__interrupt__" in paused
    assert paused["__interrupt__"][0].value["type"] == "clarify"
    assert paused.get("target_dialect", "") != "sqlite"

    # AM-16b: Multiple OLAP sources mentioned -> BLOCKED(AMBIGUOUS_TARGET_SOURCE)
    out_multi = graph.graph.invoke(
        {
            "session_id": "s_am16b",
            "thread_id": "t_am16b",
            "user_id": "u1",
            "raw_query": "在 ClickHouse 和 SQLite 里创建表 ads_multi_d，字段 dt String",
        },
        config={"configurable": {"thread_id": "t_am16b"}},
    )
    assert "__interrupt__" not in out_multi
    assert out_multi["sop_path"] == "BLOCKED"
    assert "AMBIGUOUS_TARGET_SOURCE" in out_multi.get("blocked_reason", "")
    trace_nodes = [s["node"] for s in out_multi.get("execution_trace", [])]
    assert "compile_or_draft" not in trace_nodes
