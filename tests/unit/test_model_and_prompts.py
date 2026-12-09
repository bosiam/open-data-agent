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
    }

    active_intents = {it for it in IntentType if it not in planned_v03_intents}
    assert set(canonical_cases) == active_intents, (
        f"Missing behavioral coverage for IntentTypes: {active_intents - set(canonical_cases)}"
    )

    compiled_nodes = set(agent.graph.get_graph().nodes)
    for expected_intent, (query, expected_nodes) in canonical_cases.items():
        actual_intent, _, _ = agent._classify_intent(query)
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

    assert len(meta_spy.calls) == 1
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
    fallback_intent, inline_chart, _ = agent_fallback._classify_intent(ambiguous_query)
    assert len(malformed_spy.calls) == 1
    assert fallback_intent == IntentType.DATA_QUERY.value
    assert inline_chart is False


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
        pool_dir / "blacklists.yaml",
        [
            {
                "rule_id": "bl_vault_pii",
                "domain": "logistics",
                "target_type": "table",
                "target_pattern": "vault_pii.*",
                "sensitivity_level": "L4",
                "action": "BLOCK_CONTEXT",
                "status": "active",
            }
        ],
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
