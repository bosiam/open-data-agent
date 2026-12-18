"""L1 Model Routing, Prompt Contract, Intent Classification & Cross-Domain Behavioral Tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from oda_adapters.local_adapters import SqliteQueryAdapter
from oda_adapters.mock_adapters import MockBIAdapter
from oda_agent.graph import OpenDataAgentGraph
from oda_agent.model_router import BuiltinLangChainRouter
from oda_agent.prompt_loader import PromptLoader
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_core.models import IntentType, SopPath
from oda_hub.in_process_client import InProcessHubClient
from oda_hub.yaml_repository import YamlFileHubRepository


class SpyChatModel:
    """Deterministic test double that records invocations and returns scripted responses."""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[Any] = []

    def invoke(self, messages: Any) -> SimpleNamespace:
        self.calls.append(messages)
        return SimpleNamespace(content=self.reply)


def _write_yaml(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _build_minimal_agent(
    tmp_path: Path,
    *,
    tier_models: dict[str, Any] | None = None,
) -> OpenDataAgentGraph:
    pool_dir = tmp_path / "data_pool"
    pool_dir.mkdir(parents=True, exist_ok=True)
    warehouse_db = tmp_path / "warehouse.db"
    sqlite3.connect(warehouse_db).close()
    runtime_db = tmp_path / "runtime.db"

    repo = YamlFileHubRepository(pool_dir)
    hub = InProcessHubClient(repo)
    return OpenDataAgentGraph(
        hub_client=hub,
        query_port=SqliteQueryAdapter(warehouse_db),
        bi_port=MockBIAdapter(),
        runtime_store=SqliteRuntimeStore(runtime_db),
        checkpointer=SqliteCheckpointSaver(runtime_db),
        tier_models=tier_models,
    )


def test_prompt_templates_exist_and_render_cleanly() -> None:
    """All LLM prompts must live in versioned `prompts/*.md` templates and render cleanly."""
    loader = PromptLoader()
    rendered_enhance = loader.render("query_enhance", history="Turn 1: Q=DAU", raw_query="North?")
    assert "Turn 1: Q=DAU" in rendered_enhance
    rendered_sql = loader.render(
        "sql_generate",
        dialect="clickhouse",
        dialect_hints="Use MergeTree",
        tables_desc="- t1",
        metrics_desc="- m1",
        lineage_desc="\nRecalled lineage & jobs:\n- src.t0 -> dw.t1 [type=batch_etl, job=job_1]\n",
        policy_context="",
        skill_context="",
        canonical_query="total",
        fix_section="",
    )
    assert "clickhouse" in rendered_sql
    assert "src.t0 -> dw.t1" in rendered_sql
    assert "job_1" in rendered_sql
    rendered_ans = loader.render(
        "answer_synthesize",
        raw_query="DAU?",
        draft_sql="SELECT 1",
        row_count=1,
        preview_rows=[{"a": 1}],
    )
    assert "SELECT 1" in rendered_ans
    rendered_intent = loader.render("intent_classify", raw_query="有哪些指标")
    assert "meta_qa" in rendered_intent
    assert "chitchat" in rendered_intent

    # Verify all 6 paired Chinese prompt templates (*_zh.md) exist and render cleanly
    zh_loader = PromptLoader(lang="zh")
    assert "Turn 1: Q=DAU" in zh_loader.render(
        "query_enhance", history="Turn 1: Q=DAU", raw_query="华北呢？"
    )
    assert "CANNOT_ANSWER:" in zh_loader.render(
        "sql_generate",
        dialect="clickhouse",
        dialect_hints="Use MergeTree",
        tables_desc="- t1",
        metrics_desc="- m1",
        lineage_desc="",
        policy_context="",
        skill_context="",
        canonical_query="total",
        fix_section="",
    )
    assert "SELECT 1" in zh_loader.render(
        "answer_synthesize",
        raw_query="DAU?",
        draft_sql="SELECT 1",
        row_count=1,
        preview_rows=[{"a": 1}],
    )
    assert "meta_qa" in zh_loader.render("intent_classify", raw_query="有哪些指标")
    assert "dwd_trade_orders_d" in zh_loader.render(
        "meta_qa", raw_query="有没有外卖表", catalog_context="- dwd_trade_orders_d"
    )
    assert "1" in zh_loader.render(
        "chitchat", turn_count=1, history="1. Q: DAU", raw_query="我提了几个问题"
    )


def test_model_router_resolves_per_tier_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """BuiltinLangChainRouter resolves tier_fast / tier_sql / tier_reasoning independently."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("ODA_TIER_FAST_MODEL", "gemini-fast-custom")
    monkeypatch.setenv("ODA_TIER_SQL_MODEL", "gemini-sql-custom")
    monkeypatch.delenv("ODA_TIER_REASONING_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    router = BuiltinLangChainRouter()
    assert router.resolve_config(provider="gemini", tier="tier_fast").model_name == (
        "gemini-fast-custom"
    )
    assert router.resolve_config(provider="gemini", tier="tier_sql").model_name == (
        "gemini-sql-custom"
    )
    assert router.resolve_config(provider="gemini", tier="tier_reasoning").model_name == (
        "gemini-3.5-flash-lite"
    )


def test_all_active_intent_types_classify_and_have_graph_nodes(tmp_path: Path) -> None:
    """Every active IntentType must classify canonical input and map to compiled graph nodes."""
    agent = _build_minimal_agent(tmp_path)
    planned_v03_intents = {IntentType.ANOMALY_DIAGNOSIS}

    canonical_cases: dict[IntentType, tuple[str, set[str]]] = {
        IntentType.CHITCHAT: ("你好", {"deliver_chitchat", "archive_memory"}),
        IntentType.META_QA: ("有哪些指标和表", {"context_match", "deliver_meta_qa"}),
        IntentType.DATA_QUERY: (
            "查一下最近 7 天活跃用户数",
            {"compile_or_draft", "execute_and_deliver"},
        ),
        IntentType.BI_DASHBOARD: (
            "做一个销售大屏看板",
            {"compile_or_draft", "execute_and_deliver"},
        ),
        IntentType.ETL_OR_STREAM: (
            "新建一个每日定时任务同步汇总表",
            {"compile_or_draft", "release_gate", "atomic_commit"},
        ),
        IntentType.DATA_INGESTION: (
            "把 MySQL 业务表同步到 ClickHouse",
            {"compile_or_draft", "release_gate", "atomic_commit"},
        ),
        IntentType.METRIC_CREATE: (
            "新增指标客单价",
            {"compile_or_draft", "release_gate", "atomic_commit"},
        ),
        IntentType.TABLE_CREATE: (
            "在 ClickHouse 创建表 ads_user_retention_d",
            {"compile_or_draft", "release_gate", "atomic_commit"},
        ),
    }

    active_intents = {it for it in IntentType if it not in planned_v03_intents}
    assert set(canonical_cases) == active_intents, (
        f"Missing behavioral coverage for IntentTypes: {active_intents - set(canonical_cases)}"
    )

    compiled_nodes = set(agent.graph.get_graph().nodes)
    for expected_intent, (query, expected_nodes) in canonical_cases.items():
        actual_intent = agent._classify_intent(query).intent
        assert actual_intent == expected_intent.value, (
            f"Expected {expected_intent.value} for {query!r}, got {actual_intent!r}"
        )
        missing_nodes = expected_nodes - compiled_nodes
        assert not missing_nodes, (
            f"Compiled graph is missing target nodes {missing_nodes} for {expected_intent.name}"
        )


def test_tier_fast_intent_classify_routes_meta_qa_and_falls_back_on_malformed_output(
    tmp_path: Path,
) -> None:
    """SpyChatModel on tier_fast routes meta_qa to deliver_meta_qa and safely falls back."""
    meta_spy = SpyChatModel("meta_qa")
    agent_meta = _build_minimal_agent(tmp_path / "meta", tier_models={"tier_fast": meta_spy})

    ambiguous_query = "请帮我盘点当前数据资产概况"
    out = agent_meta.graph.invoke(
        {
            "session_id": "s_spy_meta",
            "thread_id": "t_spy_meta",
            "user_id": "u_test",
            "user_role": "user",
            "raw_query": ambiguous_query,
        },
        config={"configurable": {"thread_id": "t_spy_meta"}},
    )

    assert len(meta_spy.calls) == 2
    sent_prompt = str(meta_spy.calls[0][0].content)
    assert ambiguous_query in sent_prompt
    assert "meta_qa" in sent_prompt
    assert out["intent"] == IntentType.META_QA.value
    assert out["sop_path"] == "META_QA"
    assert out["deliverable_status"] == "meta_qa"
    trace_nodes = [span["node"] for span in out.get("execution_trace", [])]
    assert "deliver_meta_qa" in trace_nodes

    malformed_spy = SpyChatModel("not_a_valid_intent_label!!!")
    agent_fallback = _build_minimal_agent(
        tmp_path / "fallback",
        tier_models={"tier_fast": malformed_spy},
    )
    fb_cls = agent_fallback._classify_intent(ambiguous_query)
    assert len(malformed_spy.calls) == 1
    assert fb_cls.intent == IntentType.DATA_QUERY.value
    assert fb_cls.inline_chart is False


def test_cross_domain_logistics_pool_works_without_agent_changes(tmp_path: Path) -> None:
    """A completely non-ecommerce logistics data_pool + SQLite DB works end-to-end."""
    pool_dir = tmp_path / "logistics_pool"
    warehouse_db = tmp_path / "logistics_warehouse.db"
    runtime_db = tmp_path / "logistics_runtime.db"

    _write_yaml(
        pool_dir / "data_sources.yaml",
        [
            {
                "source_id": "dw_logistics_sqlite",
                "name": "Logistics Analytics Warehouse (SQLite)",
                "source_role": "olap_warehouse",
                "engine_dialect": "sqlite",
                "connection_config": {"db_path": str(warehouse_db)},
                "allow_direct_query": True,
                "status": "active",
            }
        ],
    )
    _write_yaml(
        pool_dir / "catalog_mirrors.yaml",
        [
            {
                "urn": "logistics.ads_freight_shipment_d",
                "source_id": "dw_logistics_sqlite",
                "engine_dialect": "sqlite",
                "source_system": "tms_sync",
                "partition_keys": ["dt"],
                "row_count_est": 1200,
                "columns": [
                    {"name": "dt", "data_type": "TEXT", "comment": "Shipment date"},
                    {"name": "hub_zone", "data_type": "TEXT", "comment": "Dispatch hub zone"},
                    {"name": "freight_cost", "data_type": "REAL", "comment": "Freight cost in CNY"},
                    {"name": "parcel_cnt", "data_type": "INTEGER", "comment": "Shipped parcels"},
                ],
                "sample_rows": [
                    {
                        "dt": "2026-12-01",
                        "hub_zone": "华中仓",
                        "freight_cost": 15200.5,
                        "parcel_cnt": 420,
                    }
                ],
            },
            {
                "urn": "vault_pii.driver_licenses",
                "source_id": "dw_logistics_sqlite",
                "engine_dialect": "sqlite",
                "source_system": "tms_sync",
                "partition_keys": [],
                "row_count_est": 500,
                "columns": [
                    {"name": "driver_id", "data_type": "TEXT", "comment": "Driver ID"},
                    {"name": "license_no", "data_type": "TEXT", "comment": "License number"},
                ],
                "sample_rows": [],
            },
        ],
    )
    _write_yaml(
        pool_dir / "catalog_overlays.yaml",
        [
            {
                "urn": "logistics.ads_freight_shipment_d",
                "domain": "logistics",
                "business_alias": ["货运成本日表", "物流发运表"],
                "business_desc": "Daily freight cost and parcel volume by dispatch hub zone.",
                "referenced_columns": ["dt", "hub_zone", "freight_cost", "parcel_cnt"],
                "enum_dicts": {"hub_zone": ["华中仓", "西北仓"]},
                "owner": "logistics-owner",
                "updated_by_source": "manual",
                "status": "active",
            }
        ],
    )
    _write_yaml(
        pool_dir / "metrics.yaml",
        [
            {
                "metric_id": "freight_cost",
                "name": "Freight Cost",
                "aliases": ["运费", "运费总额", "货运成本"],
                "domain": "logistics",
                "definition": "Total freight shipping cost across dispatch hubs.",
                "expression_sql": "SUM(freight_cost)",
                "bound_tables": ["logistics.ads_freight_shipment_d"],
                "owner": "logistics-owner",
                "updated_by_source": "manual",
                "status": "active",
            }
        ],
    )
    _write_yaml(
        pool_dir / "governance_rules.yaml",
        {
            "version": "1.0",
            "rules": [
                {
                    "rule_id": "bl_vault_pii",
                    "scope": "global",
                    "target": "*",
                    "enabled": True,
                    "merge_strategy": "tighten_only",
                    "constraints": {
                        "blocked_table_patterns": ["vault_pii.*"],
                    },
                }
            ],
        },
    )

    with sqlite3.connect(warehouse_db) as conn:
        conn.executescript(
            """
            CREATE TABLE ads_freight_shipment_d (
                dt TEXT NOT NULL,
                hub_zone TEXT NOT NULL,
                freight_cost REAL NOT NULL,
                parcel_cnt INTEGER NOT NULL
            );
            """
        )
        conn.executemany(
            "INSERT INTO ads_freight_shipment_d VALUES (?, ?, ?, ?)",
            [
                ("2026-12-01", "华中仓", 12000.0, 300),
                ("2026-12-02", "华中仓", 18500.0, 450),
                ("2026-12-01", "西北仓", 9500.0, 210),
            ],
        )
        conn.commit()

    repo = YamlFileHubRepository(pool_dir)
    hub = InProcessHubClient(repo)
    agent = OpenDataAgentGraph(
        hub_client=hub,
        query_port=SqliteQueryAdapter(warehouse_db),
        bi_port=MockBIAdapter(),
        runtime_store=SqliteRuntimeStore(runtime_db),
        checkpointer=SqliteCheckpointSaver(runtime_db),
    )

    # 1. DATA_QUERY against logistics domain metric + enum filter
    query_out = agent.graph.invoke(
        {
            "session_id": "s_log_q",
            "thread_id": "t_log_q",
            "user_id": "u_logistics",
            "user_role": "user",
            "raw_query": "查华中仓运费总额",
        },
        config={"configurable": {"thread_id": "t_log_q"}},
    )
    assert query_out["sop_path"] == SopPath.PATH_A.value
    assert query_out["deliverable_status"] == "completed"
    qres = query_out["query_result"]
    assert qres["ok"] is True
    assert qres["row_count"] == 1
    assert qres["rows"][0]["hub_zone"] == "华中仓"
    assert qres["rows"][0]["total_freight_cost"] == pytest.approx(30500.0)

    # 2. META_QA lists logistics metadata and hides blacklisted vault_pii table
    meta_out = agent.graph.invoke(
        {
            "session_id": "s_log_meta",
            "thread_id": "t_log_meta",
            "user_id": "u_logistics",
            "user_role": "user",
            "raw_query": "有哪些指标和表",
        },
        config={"configurable": {"thread_id": "t_log_meta"}},
    )
    assert meta_out["sop_path"] == "META_QA"
    assert meta_out["deliverable_status"] == "meta_qa"
    assert "freight_cost" in meta_out["final_answer"]
    assert "logistics.ads_freight_shipment_d" in meta_out["final_answer"]
    assert "vault_pii" not in meta_out["final_answer"]

    # 3. Blacklist blocking enforces dynamic vault_pii.* rule
    blocked_out = agent.graph.invoke(
        {
            "session_id": "s_log_blk",
            "thread_id": "t_log_blk",
            "user_id": "u_logistics",
            "user_role": "user",
            "raw_query": "直接查 vault_pii.driver_licenses 明细",
        },
        config={"configurable": {"thread_id": "t_log_blk"}},
    )
    assert blocked_out["sop_path"] == SopPath.BLOCKED.value
    assert "BLACKLIST_TABLE_BLOCKED" in blocked_out["blocked_reason"]
    assert "vault_pii.*" in blocked_out["blocked_reason"]


def test_sql_generate_cannot_answer_blocks_without_running_warehouse_sql(tmp_path: Path) -> None:
    """When tier_sql returns CANNOT_ANSWER, agent refuses without falling back to full-table SQL."""
    spy_sql = SpyChatModel("CANNOT_ANSWER: 当前数据表 dwd_trade_orders_d 不包含「外卖」业务字段。")
    agent = _build_minimal_agent(
        tmp_path / "cannot_answer",
        tier_models={"tier_sql": spy_sql},
    )
    out = agent.graph.invoke(
        {
            "session_id": "s_unsat",
            "thread_id": "t_unsat",
            "user_id": "u_test",
            "user_role": "user",
            "raw_query": "看下昨天有多少外卖订单",
        },
        config={"configurable": {"thread_id": "t_unsat"}},
    )
    assert len(spy_sql.calls) == 1
    assert out["sop_path"] == SopPath.BLOCKED.value
    assert "UNSATISFIABLE_SCHEMA" in out["blocked_reason"]
    assert "外卖" in out["final_answer"]
    assert not out.get("query_result")
    nodes = [s["node"] for s in out.get("execution_trace", [])]
    assert "execute_and_deliver" not in nodes
    assert "blocked_refusal" in nodes


def test_anomaly_diagnosis_intent_returns_roadmap_notice_without_running_sql(
    tmp_path: Path,
) -> None:
    """Unimplemented v0.3 anomaly_diagnosis returns an explicit notice instead of random SQL."""
    spy_fast = SpyChatModel("anomaly_diagnosis")
    agent = _build_minimal_agent(
        tmp_path / "anomaly_notice",
        tier_models={"tier_fast": spy_fast},
    )
    out = agent.graph.invoke(
        {
            "session_id": "s_anom",
            "thread_id": "t_anom",
            "user_id": "u_test",
            "user_role": "user",
            "raw_query": "为什么昨天 DAU 突然跌了 20%",
        },
        config={"configurable": {"thread_id": "t_anom"}},
    )
    assert out["intent"] == IntentType.ANOMALY_DIAGNOSIS.value
    assert out["deliverable_status"] == "unsupported_roadmap"
    assert "v0.3" in out["final_answer"]
    assert not out.get("draft_sql")
    assert not out.get("query_result")


def test_meta_qa_uses_tier_fast_grounded_prompt_with_sanitized_catalog(tmp_path: Path) -> None:
    """META_QA delegates open-ended questions to tier_fast grounded in sanitized catalog only."""
    import shutil

    class _SeqSpy:
        def __init__(self, responses: list[str]) -> None:
            self._responses = list(responses)
            self.calls: list[list[Any]] = []

        def invoke(self, messages: list[Any], **_: Any) -> Any:
            self.calls.append(messages)
            return type("Msg", (), {"content": self._responses.pop(0)})()

    spy_fast = _SeqSpy(
        [
            "meta_qa",
            "没有找到「外卖订单表」。当前订单相关表仅包含 trade.dwd_trade_orders_d。",
        ]
    )
    pool_dir = tmp_path / "data_pool"
    shutil.copytree(Path(__file__).resolve().parents[2] / "data_pool", pool_dir)
    warehouse_db = tmp_path / "warehouse.db"
    runtime_db = tmp_path / "runtime.db"
    repo = YamlFileHubRepository(pool_dir)
    agent = OpenDataAgentGraph(
        hub_client=InProcessHubClient(repo),
        query_port=SqliteQueryAdapter(warehouse_db),
        bi_port=MockBIAdapter(),
        runtime_store=SqliteRuntimeStore(runtime_db),
        checkpointer=SqliteCheckpointSaver(runtime_db),
        tier_models={"tier_fast": spy_fast},
    )
    out = agent.graph.invoke(
        {
            "session_id": "s_mqa_llm",
            "thread_id": "t_mqa_llm",
            "user_id": "u_test",
            "user_role": "user",
            "raw_query": "现在有没有外卖订单表",
        },
        config={"configurable": {"thread_id": "t_mqa_llm"}},
    )
    assert len(spy_fast.calls) == 2
    meta_prompt = str(spy_fast.calls[1][-1].content)
    assert "dwd_trade_orders_d" in meta_prompt
    assert "ods_raw" not in meta_prompt
    assert out["deliverable_status"] == "meta_qa"
    assert "没有找到「外卖订单表」" in out["final_answer"]
    assert not out.get("draft_sql")


def test_chitchat_passes_session_history_to_tier_fast(tmp_path: Path) -> None:
    """deliver_chitchat injects prior session turns into chitchat.md for session recall."""

    class _SeqSpy:
        def __init__(self, responses: list[str]) -> None:
            self._responses = list(responses)
            self.calls: list[list[Any]] = []

        def invoke(self, messages: list[Any], **_: Any) -> Any:
            self.calls.append(messages)
            return type("Msg", (), {"content": self._responses.pop(0)})()

    spy_fast = _SeqSpy(["chitchat", "你在本会话中已经提了 1 个问题：看一下现在有哪些指标。"])
    agent = _build_minimal_agent(
        tmp_path / "chitchat_hist",
        tier_models={"tier_fast": spy_fast},
    )
    agent.runtime_store.save_turn_summary(
        "s_chat_hist",
        "t_prev",
        "看一下现在有哪些指标",
        "看一下现在有哪些指标",
        "已列出 3 个指标",
    )
    out = agent.graph.invoke(
        {
            "session_id": "s_chat_hist",
            "thread_id": "t_cur",
            "user_id": "u_test",
            "user_role": "user",
            "raw_query": "我提了几个问题",
        },
        config={"configurable": {"thread_id": "t_cur"}},
    )
    assert len(spy_fast.calls) == 2
    chat_prompt = str(spy_fast.calls[1][-1].content)
    assert "1 completed prior turns" in chat_prompt
    assert "看一下现在有哪些指标" in chat_prompt
    assert out["deliverable_status"] == "chitchat"
    assert "1 个问题" in out["final_answer"]


def test_llm_json_sql_only_dialect_guard_and_default_datasource(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LLM JSON sql_only, mismatched dialect auto-sql_only guard, and default catalog config."""
    import shutil

    from oda_core.models import DataSource, SourceRole

    # 1. Configurable default datasource via env & is_default
    sources = [
        DataSource(
            source_id="dw_sqlite",
            name="Local SQLite",
            source_role=SourceRole.OLAP_WAREHOUSE,
            engine_dialect="sqlite",
            is_default=True,
        ),
        DataSource(
            source_id="dw_clickhouse_prod",
            name="Prod CK",
            source_role=SourceRole.OLAP_WAREHOUSE,
            engine_dialect="clickhouse",
        ),
    ]
    monkeypatch.delenv("ODA_DEFAULT_DATASOURCE", raising=False)
    assert OpenDataAgentGraph._resolve_default_dialect(sources) == "sqlite"
    monkeypatch.setenv("ODA_DEFAULT_DATASOURCE", "dw_clickhouse_prod")
    assert OpenDataAgentGraph._resolve_default_dialect(sources) == "clickhouse"

    # 2. Mismatched external dialect (Spark on SQLite table) auto-routes to deliver_sql_only
    # even when sql_only=False, preventing SQLite execution errors like DATE_ADD
    pool_dir = tmp_path / "data_pool"
    shutil.copytree(Path(__file__).resolve().parents[2] / "data_pool", pool_dir)
    repo = YamlFileHubRepository(pool_dir)
    spy_fast = SpyChatModel(
        '{"intent": "data_query", "sql_only": false, "inline_chart": false, "chart_type": "bar"}'
    )
    spy_sql = SpyChatModel(
        "SELECT category, SUM(sales_amt) AS total_sales FROM ads_product_sales_d "
        "WHERE dt >= DATE_ADD(CURRENT_DATE, -7) GROUP BY category"
    )
    agent = OpenDataAgentGraph(
        hub_client=InProcessHubClient(repo),
        query_port=SqliteQueryAdapter(tmp_path / "warehouse.db"),
        bi_port=MockBIAdapter(),
        runtime_store=SqliteRuntimeStore(tmp_path / "runtime.db"),
        checkpointer=SqliteCheckpointSaver(tmp_path / "runtime.db"),
        tier_models={"tier_fast": spy_fast, "tier_sql": spy_sql},
    )
    out = agent.graph.invoke(
        {
            "session_id": "s_spark_guard",
            "thread_id": "t_spark_guard",
            "user_id": "u_test",
            "user_role": "user",
            "raw_query": "帮我写一段 Spark SQL 统计近7天销售额",
        },
        config={"configurable": {"thread_id": "t_spark_guard"}},
    )
    assert out["deliverable_status"] == "sql_only"
    assert out["target_dialect"] == "spark"
    assert not out.get("query_result")
    assert "deliver_sql_only" in [s["node"] for s in out.get("execution_trace", [])]


class _RaisingModel:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc
        self.calls: int = 0

    def invoke(self, _messages: list[Any]) -> Any:
        self.calls += 1
        raise self._exc


def test_online_llm_failure_paths_degrade_gracefully_without_crashing(tmp_path: Path) -> None:
    """P1 negative tests: tier_fast timeout, tier_sql malformed JSON, and tier_sql DDL timeout."""
    # 1. tier_fast TimeoutError -> falls back cleanly to offline_classify_intent
    timeout_fast = _RaisingModel(TimeoutError("upstream LLM timeout"))
    agent_fast = _build_minimal_agent(tmp_path / "t1", tier_models={"tier_fast": timeout_fast})
    cls = agent_fast._classify_intent("在 ClickHouse 创建表 ads_x，字段 dt String")
    assert timeout_fast.calls == 1
    assert cls.intent == IntentType.TABLE_CREATE.value
    assert cls.target_dialect == "clickhouse"

    # 2. tier_sql returns malformed JSON on metric draft -> falls back to deterministic spec
    bad_metric_llm = SpyChatModel("{not valid json!!!")
    agent_metric = _build_minimal_agent(
        tmp_path / "t2", tier_models={"tier_sql": bad_metric_llm}
    )
    spec = agent_metric._draft_metric_spec(
        {
            "canonical_query": "新增指标客单价，定义是 SUM(pay_amount)/COUNT(order_id)",
            "domain": "trade",
        },
        tables=[{"urn": "sqlite.trade.dwd_trade_orders_d", "columns": [{"name": "pay_amount"}]}],
        feedback="",
    )
    assert len(bad_metric_llm.calls) == 1
    assert spec.metric_id
    assert "SUM(pay_amount)" in spec.expression_sql

    # 3. tier_sql TimeoutError on DDL generation -> falls back to deterministic CREATE TABLE
    timeout_ddl = _RaisingModel(TimeoutError("ddl LLM timeout"))
    agent_ddl = _build_minimal_agent(tmp_path / "t3", tier_models={"tier_sql": timeout_ddl})
    ddl = agent_ddl._draft_table_create_ddl(
        {"canonical_query": "在 ClickHouse 创建表 ads_ret_d，字段 dt String, uid String"},
        tables=[],
        dialect="clickhouse",
        feedback="",
    )
    assert timeout_ddl.calls == 1
    assert "CREATE TABLE" in ddl.upper()
    assert "ads_ret_d" in ddl

    # 4. llm_helpers.py SQL/rewrite/synthesize helpers return None safely on LLM error
    timeout_all = _RaisingModel(TimeoutError("llm helper timeout"))
    agent_all = _build_minimal_agent(
        tmp_path / "t4",
        tier_models={
            "tier_fast": timeout_all,
            "tier_sql": timeout_all,
            "tier_reasoning": timeout_all,
        },
    )
    base_state: dict[str, Any] = {
        "session_id": "s_err",
        "raw_query": "查昨天 DAU",
        "canonical_query": "查昨天 DAU",
        "draft_sql": "SELECT 1",
    }
    assert agent_all._generate_sql_with_llm(base_state) is None
    assert (
        agent_all._rewrite_followup_with_llm(
            "那华东呢",
            [{"turn_index": 1, "canonical_query": "查华南 DAU", "key_numeric_result": "100"}],
        )
        is None
    )
    assert agent_all._synthesize_chitchat_with_llm(base_state) is None
    assert agent_all._synthesize_meta_qa_with_llm("有哪些表", "Tables: none") is None
    assert agent_all._synthesize_answer_with_llm(base_state, [{"a": 1}], 1) is None


def test_routing_pure_functions_all_branches() -> None:
    """Direct table-driven unit tests for all 7 pure conditional-edge routers in routing.py."""
    from oda_agent.routing import (
        route_after_commit,
        route_after_complexity,
        route_after_enhance,
        route_after_guardrails,
        route_after_intake,
        route_after_match,
        route_after_release_gate,
    )

    assert route_after_intake({"blocked_reason": "X"}) == "blocked"
    assert route_after_intake({"intent": "chitchat"}) == "chitchat"
    assert route_after_intake({"intent": "anomaly_diagnosis"}) == "chitchat"
    assert route_after_intake({"intent": "data_query"}) == "continue"

    assert (
        route_after_enhance({"blocked_reason": "X"}, has_fast_llm=True, user_prefs={}) == "blocked"
    )
    assert (
        route_after_enhance({"needs_clarification": True}, has_fast_llm=True, user_prefs={})
        == "clarify"
    )
    assert (
        route_after_enhance(
            {"canonical_query": "新客复购率怎么算"}, has_fast_llm=False, user_prefs={}
        )
        == "clarify"
    )
    assert (
        route_after_enhance(
            {"canonical_query": "查昨天 DAU"}, has_fast_llm=False, user_prefs={}
        )
        == "match"
    )

    assert route_after_match({"blocked_reason": "X"}) == "blocked"
    assert route_after_match({"intent": "meta_qa"}) == "meta_qa"
    assert route_after_match({"intent": "data_query"}) == "check"

    assert route_after_complexity({"blocked_reason": "X"}) == "blocked"
    assert route_after_complexity({}) == "draft"

    assert route_after_guardrails({"blocked_reason": "X"}) == "blocked"
    assert route_after_guardrails({"guardrail_retry_pending": True}) == "retry"
    assert route_after_guardrails({"sql_only": True, "sop_path": "PATH_A"}) == "sql_only"
    assert route_after_guardrails({"sop_path": "PATH_B"}) == "release_gate"
    assert route_after_guardrails({"sop_path": "PATH_C"}) == "release_gate"
    assert (
        route_after_guardrails(
            {"sop_path": "PATH_A", "target_dialect": "spark"},
            supported_dialects={"sqlite"},
        )
        == "sql_only"
    )
    assert (
        route_after_guardrails(
            {"sop_path": "PATH_A", "target_dialect": "sqlite"},
            supported_dialects={"sqlite"},
        )
        == "execute"
    )

    assert route_after_release_gate({"status": "approved"}) == "commit"
    assert route_after_release_gate({"status": "cancelled"}) == "cancel"
    assert route_after_release_gate({"status": "revising"}) == "revise"

    assert route_after_commit({"approval_mode": "staged", "current_stage": "bi"}) == "next_stage"
    assert route_after_commit({"approval_mode": "staged", "draft_sql": "SELECT 1"}) == "execute"
    assert route_after_commit({"approval_mode": "bundled"}) == "archive"
