"""L2 SPI contract tests for QueryPort (SQLite demo warehouse) and IngestionPort (mock)."""

from __future__ import annotations

import sys
from pathlib import Path

from oda_adapters.local_adapters import MockIngestionAdapter, SqliteQueryAdapter
from oda_core.ports import IngestionPort, QueryPort

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from seed_demo_warehouse import seed_demo_warehouse  # noqa: E402


def test_sqlite_query_adapter_contract(tmp_path: Path) -> None:
    db_file = seed_demo_warehouse(tmp_path / "demo.db")
    adapter = SqliteQueryAdapter(db_file)
    assert isinstance(adapter, QueryPort)

    explain = adapter.explain_sql(
        "SELECT dt, SUM(dau) AS total_dau FROM ads_traffic_dau_d GROUP BY dt"
    )
    assert explain.ok

    result = adapter.execute_readonly(
        "SELECT dt, SUM(dau) AS total_dau FROM ads_traffic_dau_d GROUP BY dt ORDER BY dt"
    )
    assert result.ok
    assert result.row_count == 7

    # Destructive query is blocked at QueryPort boundary
    blocked = adapter.execute_readonly("DROP TABLE ads_traffic_dau_d")
    assert not blocked.ok
    assert "NO_DELETE_VIOLATION" in blocked.error


def test_mock_ingestion_adapter_contract() -> None:
    adapter = MockIngestionAdapter()
    assert isinstance(adapter, IngestionPort)

    spec = adapter.generate_sync_spec(
        source_urn="ods_raw.user_orders",
        target_urn="trade.dwd_trade_orders_d",
        incremental_column="updated_at",
    )
    assert spec["mode"] == "incremental"

    draft = adapter.submit_draft_sync(spec)
    assert draft["status"] == "DRAFT"

    published = adapter.publish_sync(draft["draft_id"])
    assert published["status"] == "ONLINE"
