"""L2 SPI contract tests for HubRepository & HubClient."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from oda_core.models import (
    AssetStatus,
    CatalogPhysicalMirror,
    ColumnMeta,
    ContextRecallRequest,
    IntentType,
    MetricSpec,
    ReleaseBundle,
    ReleaseDecision,
    ReleaseStatus,
    UserRole,
)
from oda_core.ports import HubClient, HubRepository
from oda_hub.in_process_client import InProcessHubClient, PermissionDeniedError
from oda_hub.yaml_repository import YamlFileHubRepository

SEED_DIR = Path(__file__).resolve().parents[2] / "data_pool"


@pytest.fixture
def temp_pool(tmp_path: Path) -> Path:
    dest = tmp_path / "data_pool"
    shutil.copytree(SEED_DIR, dest)
    return dest


def test_protocol_conformance(temp_pool: Path) -> None:
    repo = YamlFileHubRepository(temp_pool)
    client = InProcessHubClient(repo)
    assert isinstance(repo, HubRepository)
    assert isinstance(client, HubClient)


def test_dual_table_isolation_and_drift_warning(temp_pool: Path) -> None:
    repo = YamlFileHubRepository(temp_pool)
    # Physical sync drops column `dau` which overlay references
    updated_mirror = CatalogPhysicalMirror(
        urn="traffic.ads_traffic_dau_d",
        source_id="dw_demo_sqlite",
        engine_dialect="sqlite",
        columns=[
            ColumnMeta(name="dt", data_type="TEXT"),
            ColumnMeta(name="channel", data_type="TEXT"),
        ],
    )
    overlay = repo.sync_physical_mirror(updated_mirror)
    assert overlay is not None
    assert overlay.drift_warning is True
    # Business description & owner must NOT be wiped by physical sync
    assert overlay.owner == "traffic-owner"
    assert "Daily active users" in overlay.business_desc


def test_agent_draft_never_overwrites_manual_metrics_and_no_physical_delete(
    temp_pool: Path,
) -> None:
    repo = YamlFileHubRepository(temp_pool)
    draft = MetricSpec(
        metric_id="dau",
        name="DAU Draft",
        definition="Agent proposed overwrite",
        bound_tables=["traffic.ads_traffic_dau_d"],
    )
    draft_path = repo.save_metric_draft(draft)
    assert Path(draft_path).exists()

    # Manual active metric in metrics.yaml remains untouched
    active_dau = next(m for m in repo.list_metrics(active_only=True) if m.metric_id == "dau")
    assert active_dau.name == "DAU"

    # Soft-disable works without physically deleting the record
    disabled = repo.disable_metric("dau")
    assert disabled.status == AssetStatus.DISABLED
    assert all(m.metric_id != "dau" for m in repo.list_metrics(active_only=True))
    assert any(m.metric_id == "dau" for m in repo.list_metrics(active_only=False))


def test_intent_driven_recall_and_blacklist_filtering(temp_pool: Path) -> None:
    client = InProcessHubClient(YamlFileHubRepository(temp_pool))

    # 1. Pure data query: should recall metric + bound table, 0 lineage, 0 blacklisted tables
    res_query = client.recall_context(
        ContextRecallRequest(
            canonical_query="最近7天每天的 DAU 是多少", intent=IntentType.DATA_QUERY
        )
    )
    assert any(m.metric_id == "dau" for m in res_query.metrics)
    assert any(t.urn == "traffic.ads_traffic_dau_d" for t in res_query.tables)
    assert all(not t.urn.startswith("ods_raw.") for t in res_query.tables)
    assert res_query.lineage == []

    # 2. Detail query containing metric term ("有效订单"): hits valid_order metric filter
    res_detail = client.recall_context(
        ContextRecallRequest(
            canonical_query="查昨天华东区有效订单里实付金额超过5000的明细",
            intent=IntentType.DATA_QUERY,
        )
    )
    assert any(m.metric_id == "valid_order" for m in res_detail.metrics)

    # 3. ETL / Ingestion intent: loads lineage
    res_etl = client.recall_context(
        ContextRecallRequest(
            canonical_query="排查 product.ads_product_sales_d 上游依赖",
            intent=IntentType.ETL_OR_STREAM,
        )
    )
    assert len(res_etl.lineage) >= 1


def test_release_bundle_sod_and_role_enforcement(temp_pool: Path) -> None:
    client = InProcessHubClient(YamlFileHubRepository(temp_pool))
    bundle = ReleaseBundle(
        bundle_id="rb_001",
        task_id="task_001",
        thread_id="thread_001",
        domain="trade",
        applicant_id="u_alice",
        bundle_payload={"ddl": "CREATE TABLE ads_sales_daily ..."},
    )
    client.submit_release_bundle(bundle)

    # Non-admin cannot approve
    with pytest.raises(PermissionDeniedError) as exc_role:
        client.decide_release(
            "rb_001",
            ReleaseDecision(approver_id="u_bob", approver_role=UserRole.USER, decision="approve"),
        )
    assert exc_role.value.code == "ROLE_FORBIDDEN"

    # SoD: Alice (even as Admin) cannot approve her own bundle
    with pytest.raises(PermissionDeniedError) as exc_sod:
        client.decide_release(
            "rb_001",
            ReleaseDecision(
                approver_id="u_alice", approver_role=UserRole.ADMIN, decision="approve"
            ),
        )
    assert exc_sod.value.code == "SOD_VIOLATION"

    # Bob (Admin != Alice) approves successfully
    approved = client.decide_release(
        "rb_001",
        ReleaseDecision(
            approver_id="u_bob", approver_role=UserRole.ADMIN, decision="approve", comment="LGTM"
        ),
    )
    assert approved.status == ReleaseStatus.APPROVED
    assert approved.approver_id == "u_bob"


def test_rc05_governance_rules_and_unified_blacklists_contract(temp_pool: Path) -> None:
    """RC-05: Governance rules load cleanly and blacklists are derived without blacklists.yaml."""
    from oda_core.policy import DefaultPolicyEngine
    from oda_core.ports import PolicyEnginePort

    assert isinstance(DefaultPolicyEngine(), PolicyEnginePort)
    assert not (temp_pool / "blacklists.yaml").exists()

    repo = YamlFileHubRepository(temp_pool)
    client = InProcessHubClient(repo)
    rules = client.list_governance_rules()
    assert any(r.rule_id == "global_defaults" for r in rules)
    assert any(r.rule_id == "global_security_redlines" for r in rules)

    blacklists = client.list_blacklists()
    patterns = {b.target_pattern for b in blacklists}
    assert {"ods_raw.*", "*.phone", "*.id_card"}.issubset(patterns)


def test_am06_hub_client_metrics_mirrors_and_insert_only_idempotent_promote(
    temp_pool: Path,
) -> None:
    """AM-06: list_metrics, list_physical_mirrors, METRIC_CREATE recall, insert-only."""
    repo = YamlFileHubRepository(temp_pool)
    client = InProcessHubClient(repo)
    assert isinstance(client, HubClient)

    assert any(m.metric_id == "dau" for m in client.list_metrics())
    assert any(p.urn == "traffic.ads_traffic_dau_d" for p in client.list_physical_mirrors())

    recalled = client.recall_context(
        ContextRecallRequest(canonical_query="新增指标 DAU", intent=IntentType.METRIC_CREATE)
    )
    assert any(m.metric_id == "dau" for m in recalled.metrics)

    # 1. Duplicate name/alias conflict raises DUPLICATE_METRIC_EXISTS (case-insensitive exact match)
    dup_draft = MetricSpec(
        metric_id="custom_dau_2",
        name="dau",
        aliases=["日活"],
        definition="Duplicate DAU test",
        expression_sql="COUNT(user_id)",
        bound_tables=["traffic.ads_traffic_dau_d"],
    )
    dup_path = repo.save_metric_draft(dup_draft)
    with pytest.raises(ValueError, match="DUPLICATE_METRIC_EXISTS"):
        repo.promote_metric_draft(dup_path)

    # 2. Brand-new metric promotes cleanly, and exact same replay is idempotent
    aov_draft = MetricSpec(
        metric_id="aov",
        name="客单价",
        aliases=["平均客单价"],
        definition="Average order value",
        expression_sql="SUM(pay_amount) / COUNT(order_id)",
        filter_sql="is_test = 0",
        bound_tables=["trade.dwd_trade_orders_d"],
    )
    aov_path = repo.save_metric_draft(aov_draft)
    promoted1 = repo.promote_metric_draft(aov_path)
    assert promoted1 is not None
    assert promoted1.metric_id == "aov"
    promoted2 = repo.promote_metric_draft(aov_path)
    assert promoted2 is not None
    assert promoted2.metric_id == "aov"
    assert sum(1 for m in repo.list_metrics() if m.metric_id == "aov") == 1
