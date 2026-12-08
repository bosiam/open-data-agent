"""L3 Integration Tests for M2-00: Mock MySQL -> ClickHouse Data Ingestion closed loop."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
from langgraph.types import Command
from oda_adapters.local_adapters import (
    MockIngestionAdapter,
    MockMySqlCatalogAdapter,
    SqliteQueryAdapter,
)
from oda_adapters.mock_adapters import JsonlFileTracingAdapter, MockBIAdapter
from oda_agent.graph import OpenDataAgentGraph
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_core.models import (
    ContextRecallRequest,
    IntentType,
    ReleaseDecision,
    UserRole,
)
from oda_core.security import SqlglotValidator
from oda_hub.in_process_client import InProcessHubClient, PermissionDeniedError
from oda_hub.yaml_repository import YamlFileHubRepository

SEED_DIR = Path(__file__).resolve().parents[2] / "data_pool"
SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from seed_demo_warehouse import seed_demo_warehouse  # noqa: E402


def _build_env(
    tmp_path: Path,
) -> tuple[OpenDataAgentGraph, InProcessHubClient, YamlFileHubRepository]:
    pool_dir = tmp_path / "data_pool"
    shutil.copytree(SEED_DIR, pool_dir)
    demo_db = seed_demo_warehouse(tmp_path / "demo_warehouse.db")
    runtime_db = tmp_path / "oda_runtime.db"

    repo = YamlFileHubRepository(pool_dir)
    hub_client = InProcessHubClient(repo)
    agent = OpenDataAgentGraph(
        hub_client=hub_client,
        query_port=SqliteQueryAdapter(demo_db),
        bi_port=MockBIAdapter(),
        ingestion_port=MockIngestionAdapter(),
        catalog_port=MockMySqlCatalogAdapter(),
        runtime_store=SqliteRuntimeStore(runtime_db),
        checkpointer=SqliteCheckpointSaver(runtime_db),
        tracing_adapter=JsonlFileTracingAdapter(tmp_path / "traces.jsonl"),
    )
    return agent, hub_client, repo


def test_mysql_to_clickhouse_ingestion_end_to_end_closed_loop(tmp_path: Path) -> None:
    agent, hub_client, repo = _build_env(tmp_path)
    cfg = {"configurable": {"thread_id": "t_ingest_1"}}

    # 1. User supplies unregistered MySQL ip/port/table (NO password in chat!)
    paused_bind = agent.graph.invoke(
        {
            "session_id": "s_ingest_1",
            "thread_id": "t_ingest_1",
            "user_id": "u_alice",
            "user_role": UserRole.ADMIN.value,
            "raw_query": (
                "请把这个MySQL业务表接入到ClickHouse数据仓库里 ip:10.0.1.8 port:3306 table:t"
            ),
        },
        config=cfg,
    )
    assert "__interrupt__" in paused_bind
    bind_payload = paused_bind["__interrupt__"][0].value
    assert bind_payload["type"] == "bind_datasource"
    assert "secret_ref" in bind_payload["question"]

    # 2. User provides safe secret_ref -> Pull sniff + CK DDL + Release Gate
    paused_gate = agent.graph.invoke(
        Command(resume="env://BIZ_MYSQL_10_0_1_8_PASSWORD"), config=cfg
    )
    assert "__interrupt__" in paused_gate
    gate_payload = paused_gate["__interrupt__"][0].value
    assert gate_payload["type"] == "release_gate"
    bundle_id = gate_payload["bundle_id"]

    bundle = repo.get_release_bundle(bundle_id)
    assert bundle is not None
    ddl = bundle.bundle_payload["draft_ddl"]
    # Validate generated ClickHouse MergeTree DDL with real clickhouse dialect parser
    ck_val = SqlglotValidator().validate_safe(
        ddl, dialect="clickhouse", allow_ddl=True, default_limit=None
    )
    assert ck_val.is_valid, f"Invalid CK DDL: {ck_val.violations} | {ddl}"
    assert "MergeTree" in ddl
    # L4 sensitive column `phone` MUST be stripped from target DDL & sync spec
    assert "phone" not in ddl.lower()
    assert "phone" in bundle.bundle_payload["stripped_sensitive_columns"]

    # 3. SoD: Alice cannot self-approve
    with pytest.raises(PermissionDeniedError) as exc:
        hub_client.decide_release(
            bundle_id,
            ReleaseDecision(
                approver_id="u_alice", approver_role=UserRole.ADMIN, decision="approve"
            ),
        )
    assert exc.value.code == "SOD_VIOLATION"

    # 4. Bob approves -> atomic_commit publishes sync + writes mirror, lineage, and jobs.yaml
    hub_client.decide_release(
        bundle_id,
        ReleaseDecision(
            approver_id="u_bob", approver_role=UserRole.ADMIN, decision="approve", comment="LGTM"
        ),
    )
    resumed = agent.graph.invoke(
        Command(resume={"decision": "approve", "approver_id": "u_bob"}), config=cfg
    )
    assert resumed["status"] == "completed"
    assert resumed["deliverable_status"] == "published"

    # 5. Immediate metadata & lineage & jobs recall works on the newly ingested table
    recall = hub_client.recall_context(
        ContextRecallRequest(
            canonical_query="clickhouse.ods.t 血缘与同步任务",
            intent=IntentType.DATA_INGESTION,
        )
    )
    target_tbl = next((t for t in recall.tables if t.urn == "clickhouse.ods.t"), None)
    assert target_tbl is not None
    assert target_tbl.engine_dialect == "clickhouse"
    assert all(c.name != "phone" for c in target_tbl.columns)
    assert any(
        e.upstream_urn == "mysql.biz.t" and e.downstream_urn == "clickhouse.ods.t"
        for e in recall.lineage
    )
    assert any(j["target_urns"] == ["clickhouse.ods.t"] for j in recall.existing_jobs)


def test_plaintext_password_in_chat_is_rejected_and_not_persisted(tmp_path: Path) -> None:
    agent, _, _ = _build_env(tmp_path)
    cfg = {"configurable": {"thread_id": "t_ingest_bad"}}
    out = agent.graph.invoke(
        {
            "session_id": "s_ingest_bad",
            "thread_id": "t_ingest_bad",
            "user_id": "u_alice",
            "user_role": UserRole.USER.value,
            "raw_query": "把MySQL接入CK ip:10.0.1.8 port:3306 password:mySecret123 table:t",
        },
        config=cfg,
    )
    assert out["status"] == "rejected"
    assert "PLAINTEXT_SECRET_FORBIDDEN" in out["blocked_reason"]
    # Verify plaintext password was NEVER persisted into task_messages
    import sqlite3

    with sqlite3.connect(tmp_path / "oda_runtime.db") as conn:
        rows = conn.execute("SELECT content FROM task_messages").fetchall()
    assert all("mySecret123" not in r[0] for r in rows)


def test_invalid_plaintext_secret_ref_is_rejected(tmp_path: Path) -> None:
    agent, _, repo = _build_env(tmp_path)
    cfg = {"configurable": {"thread_id": "t_ingest_bad_ref"}}
    agent.graph.invoke(
        {
            "session_id": "s_ingest_bad_ref",
            "thread_id": "t_ingest_bad_ref",
            "user_id": "u_alice",
            "user_role": UserRole.ADMIN.value,
            "raw_query": "请把这个MySQL业务表接入ClickHouse ip:10.0.1.9 port:3306 table:t",
        },
        config=cfg,
    )
    out = agent.graph.invoke(Command(resume="plaintext_raw_pwd_123"), config=cfg)
    assert out["status"] == "rejected"
    assert "INVALID_SECRET_REF" in out["blocked_reason"]
    assert all(
        str(ds.connection_config.get("host")) != "10.0.1.9" for ds in repo.list_data_sources()
    )
