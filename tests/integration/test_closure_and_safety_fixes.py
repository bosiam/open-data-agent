"""End-to-end Producer -> Consumer -> Side-Effect closure tests for the 7 audited gaps."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

from langgraph.types import Command
from oda_adapters.local_adapters import (
    MockIngestionAdapter,
    MockMySqlCatalogAdapter,
    SqliteQueryAdapter,
)
from oda_adapters.mock_adapters import MockBIAdapter
from oda_agent.graph import OpenDataAgentGraph
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_core.models import (
    CatalogBusinessOverlay,
    CatalogPhysicalMirror,
    ColumnMeta,
    ContextRecallRequest,
    DataSource,
    IntentType,
    QueryExecutionResult,
    QueryExplainResult,
    SourceRole,
)
from oda_hub.in_process_client import InProcessHubClient
from oda_hub.yaml_repository import YamlFileHubRepository

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from seed_demo_warehouse import seed_demo_warehouse  # noqa: E402


class DialectCapturingQueryPort:
    def __init__(self) -> None:
        self.dialects_seen: list[str] = []

    def explain_sql(self, sql: str, dialect: str = "sqlite") -> QueryExplainResult:
        return QueryExplainResult(ok=True, estimated_rows=5)

    def execute_readonly(
        self, sql: str, dialect: str = "sqlite", limit: int = 100
    ) -> QueryExecutionResult:
        self.dialects_seen.append(dialect)
        return QueryExecutionResult(ok=True, columns=["c"], rows=[{"c": 1}], row_count=1)


def _setup_agent(
    tmp_path: Path, query_port: Any | None = None, max_revisions: int = 3
) -> tuple[OpenDataAgentGraph, YamlFileHubRepository, InProcessHubClient]:
    pool_dir = tmp_path / "data_pool"
    shutil.copytree(REPO_ROOT / "data_pool", pool_dir)
    demo_db = seed_demo_warehouse(tmp_path / "demo_warehouse.db")
    runtime_db = tmp_path / "oda_runtime.db"
    repo = YamlFileHubRepository(pool_dir)
    hub = InProcessHubClient(repo)
    agent = OpenDataAgentGraph(
        hub_client=hub,
        query_port=query_port or SqliteQueryAdapter(demo_db),
        bi_port=MockBIAdapter(),
        ingestion_port=MockIngestionAdapter(),
        catalog_port=MockMySqlCatalogAdapter(),
        runtime_store=SqliteRuntimeStore(runtime_db),
        checkpointer=SqliteCheckpointSaver(runtime_db),
        max_revisions=max_revisions,
    )
    return agent, repo, hub


def test_metric_approval_promotes_to_active_and_recalls_next_turn(tmp_path: Path) -> None:
    """Gap #1: Approving a Path C metric promotes it into metrics.yaml & recalls on next turn."""
    agent, repo, hub = _setup_agent(tmp_path)
    cfg = {"configurable": {"thread_id": "t_promote_metric"}}

    r1 = agent.graph.invoke(
        {
            "session_id": "s_pm1",
            "thread_id": "t_promote_metric",
            "user_id": "u_analyst",
            "user_role": "user",
            "raw_query": "帮我注册新指标退款率并建加工表查询结果",
            "approval_mode": "staged",
        },
        config=cfg,
    )
    assert r1["__interrupt__"][0].value["stage"] == "metric"

    # Approve Stage 1 (metric_owner) -> promotes draft into active metrics.yaml
    r2 = agent.graph.invoke(Command(resume={"decision": "approve"}), config=cfg)
    assert r2["__interrupt__"][0].value["stage"] == "ddl_job"

    # Side-effect verification: next turn recall_context immediately finds the new active metric
    active_ids = [m.metric_id for m in repo.list_metrics(active_only=True)]
    assert any(mid.startswith("custom_metric_") for mid in active_ids)
    recalled = hub.recall_context(
        ContextRecallRequest(canonical_query="查昨天退款率", intent=IntentType.DATA_QUERY)
    )
    assert any("退款率" in m.aliases for m in recalled.metrics)


def test_release_gate_cancel_and_max_revisions_stop_loop(tmp_path: Path) -> None:
    """Gap #2: Explicit cancel or exceeding max_revisions exits cleanly to cancelled."""
    agent, _, _ = _setup_agent(tmp_path, max_revisions=2)

    # Case A: explicit cancel on first rejection
    cfg1 = {"configurable": {"thread_id": "t_cancel_1"}}
    agent.graph.invoke(
        {
            "session_id": "s_c1",
            "thread_id": "t_cancel_1",
            "user_id": "u_a",
            "user_role": "user",
            "raw_query": "帮我注册新指标退款率并建加工表",
            "approval_mode": "staged",
        },
        config=cfg1,
    )
    res_cancel = agent.graph.invoke(
        Command(resume={"decision": "cancel", "comment": "口径不符合规范，取消需求"}),
        config=cfg1,
    )
    assert "__interrupt__" not in res_cancel
    assert res_cancel["status"] == "cancelled"

    # Case B: hitting max_revisions=2 terminates instead of looping infinitely
    cfg2 = {"configurable": {"thread_id": "t_cancel_2"}}
    agent.graph.invoke(
        {
            "session_id": "s_c2",
            "thread_id": "t_cancel_2",
            "user_id": "u_a",
            "user_role": "user",
            "raw_query": "帮我注册新指标退款率并建加工表",
            "approval_mode": "staged",
        },
        config=cfg2,
    )
    r_rej1 = agent.graph.invoke(
        Command(resume={"decision": "reject", "comment": "修改口径1"}), config=cfg2
    )
    assert "__interrupt__" in r_rej1
    r_rej2 = agent.graph.invoke(
        Command(resume={"decision": "reject", "comment": "仍不合理"}), config=cfg2
    )
    assert "__interrupt__" not in r_rej2
    assert r_rej2["status"] == "cancelled"


def test_metadata_allow_direct_query_false_blocks_without_keywords(tmp_path: Path) -> None:
    """Gap #3: Table with allow_direct_query=False is blocked even without '主库' keyword."""
    agent, repo, _ = _setup_agent(tmp_path)
    repo.register_data_source(
        DataSource(
            source_id="crm_oltp_db",
            name="CRM OLTP",
            source_role=SourceRole.OLTP_BUSINESS,
            engine_dialect="mysql",
            connection_config={"host": "10.0.9.9", "port": 3306},
            secret_ref="env://CRM_PWD",
            allow_direct_query=False,
        )
    )
    repo.sync_physical_mirror(
        CatalogPhysicalMirror(
            urn="mysql.crm.vip_ledger",
            source_id="crm_oltp_db",
            engine_dialect="mysql",
            columns=[ColumnMeta(name="id", data_type="BIGINT")],
        )
    )
    out = agent.graph.invoke(
        {
            "session_id": "s_oltp_meta",
            "thread_id": "t_oltp_meta",
            "user_id": "u_biz",
            "user_role": "user",
            "raw_query": "查一下 vip_ledger 表数据",
        },
        config={"configurable": {"thread_id": "t_oltp_meta"}},
    )
    assert out["sop_path"] == "BLOCKED"
    assert "OLTP_PROTECTED" in out["blocked_reason"]


def test_complexity_check_blocks_duplicate_online_ingestion_job(tmp_path: Path) -> None:
    """Gap #4: Re-requesting an already-online ingestion job is blocked via recalled_jobs."""
    agent, _, _ = _setup_agent(tmp_path)

    # First ingestion commits job_sync_orders -> clickhouse.ods.orders (status=online)
    cfg1 = {"configurable": {"thread_id": "t_dup_1"}}
    agent.graph.invoke(
        {
            "session_id": "s_d1",
            "thread_id": "t_dup_1",
            "user_id": "u_eng",
            "user_role": "user",
            "raw_query": "把 MySQL ip:10.0.1.9 port:3306 table:orders 同步到 ClickHouse",
        },
        config=cfg1,
    )
    agent.graph.invoke(Command(resume="env://MYSQL_RO_PWD"), config=cfg1)
    r_done = agent.graph.invoke(Command(resume={"decision": "approve"}), config=cfg1)
    assert r_done["status"] == "completed"

    # Second identical ingestion request detects existing online job in complexity_check
    cfg2 = {"configurable": {"thread_id": "t_dup_2"}}
    r_dup = agent.graph.invoke(
        {
            "session_id": "s_d2",
            "thread_id": "t_dup_2",
            "user_id": "u_eng",
            "user_role": "user",
            "raw_query": "把 MySQL ip:10.0.1.9 port:3306 table:orders 同步到 ClickHouse",
        },
        config=cfg2,
    )
    assert "__interrupt__" not in r_dup
    assert r_dup["sop_path"] == "BLOCKED"
    assert "DUPLICATE_JOB_EXISTS" in r_dup["blocked_reason"]
    assert r_dup["matched_existing_job"]["job_id"] == "job_sync_orders"


def test_recall_context_strips_blacklisted_columns_and_sample_fields(tmp_path: Path) -> None:
    """Gap #5: recall_context strips *.phone from both columns and sample_rows."""
    _, repo, hub = _setup_agent(tmp_path)
    repo.sync_physical_mirror(
        CatalogPhysicalMirror(
            urn="dw.crm.customers",
            source_id="dw_sqlite_demo",
            engine_dialect="sqlite",
            columns=[
                ColumnMeta(name="user_id", data_type="BIGINT"),
                ColumnMeta(name="phone", data_type="VARCHAR(32)"),
            ],
            sample_rows=[{"user_id": 1, "phone": "13800138000"}],
        )
    )
    resp = hub.recall_context(
        ContextRecallRequest(canonical_query="查 customers 用户数", intent=IntentType.DATA_QUERY)
    )
    cust = next(t for t in resp.tables if t.urn == "dw.crm.customers")
    assert all(c.name != "phone" for c in cust.columns)
    assert all("phone" not in row for row in cust.sample_rows)


def test_chinese_table_recall_works_with_more_than_five_tables(tmp_path: Path) -> None:
    """Gap #6: With >5 tables (no fallback mask), unspaced Chinese query recalls target table."""
    _, repo, hub = _setup_agent(tmp_path)
    overlays = repo.list_business_overlays()
    for idx in range(6):
        urn = f"dw.extra.table_{idx}"
        repo.sync_physical_mirror(
            CatalogPhysicalMirror(
                urn=urn,
                source_id="dw_sqlite_demo",
                engine_dialect="sqlite",
                columns=[ColumnMeta(name="id", data_type="INT")],
            )
        )
        overlays.append(
            CatalogBusinessOverlay(
                urn=urn,
                domain="extra",
                business_alias=[f"仓储物流表{idx}" if idx == 4 else f"辅助维度表{idx}"],
                business_desc=f"Extra table {idx}",
            )
        )
    repo._write_yaml(
        repo.root / "catalog_overlays.yaml", [o.model_dump(mode="json") for o in overlays]
    )
    assert len(repo.list_merged_catalog()) >= 9

    resp = hub.recall_context(
        ContextRecallRequest(canonical_query="帮我查下仓储物流明细", intent=IntentType.DATA_QUERY)
    )
    recalled_urns = [t.urn for t in resp.tables]
    assert "dw.extra.table_4" in recalled_urns


def test_execute_and_deliver_forwards_target_dialect(tmp_path: Path) -> None:
    """Gap #7: _node_execute_and_deliver forwards state['target_dialect'] to QueryPort."""
    spy_q = DialectCapturingQueryPort()
    agent, _, _ = _setup_agent(tmp_path, query_port=spy_q)
    agent.graph.invoke(
        {
            "session_id": "s_dial",
            "thread_id": "t_dial",
            "user_id": "u_dev",
            "user_role": "user",
            "raw_query": "用 ClickHouse 查昨天 DAU",
        },
        config={"configurable": {"thread_id": "t_dial"}},
    )
    assert spy_q.dialects_seen == ["clickhouse"]


def test_catalog_overlay_sensitivity_overrides_strip_and_block(tmp_path: Path) -> None:
    """Catalog overlay L3/L4 sensitivity_overrides are stripped in recall_context."""
    _, repo, hub = _setup_agent(tmp_path)
    repo.sync_physical_mirror(
        CatalogPhysicalMirror(
            urn="dw.hr.employees",
            source_id="dw_demo_sqlite",
            engine_dialect="sqlite",
            columns=[
                ColumnMeta(name="emp_id", data_type="BIGINT"),
                ColumnMeta(name="bank_account", data_type="VARCHAR(64)"),
            ],
            sample_rows=[{"emp_id": 101, "bank_account": "6222-0000-1111"}],
        )
    )
    overlays = repo.list_business_overlays()
    overlays.append(
        CatalogBusinessOverlay(
            urn="dw.hr.employees",
            domain="hr",
            business_alias=["员工表"],
            sensitivity_overrides={"bank_account": "L4"},
        )
    )
    repo._write_yaml(
        repo.root / "catalog_overlays.yaml", [o.model_dump(mode="json") for o in overlays]
    )

    resp = hub.recall_context(
        ContextRecallRequest(canonical_query="查员工表人数", intent=IntentType.DATA_QUERY)
    )
    emp = next(t for t in resp.tables if t.urn == "dw.hr.employees")
    assert all(c.name != "bank_account" for c in emp.columns)
    assert all("bank_account" not in row for row in emp.sample_rows)

