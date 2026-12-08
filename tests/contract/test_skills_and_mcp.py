"""L2 Contract Tests for LocalFilesystemSkillAdapter (SKILL.md) and OdaMcpServer (JSON-RPC 2.0)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from oda_adapters.local_adapters import LocalFilesystemSkillAdapter

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from oda_mcp_server import OdaMcpServer  # noqa: E402


def test_skill_registry_progressive_disclosure_and_matching() -> None:
    reg = LocalFilesystemSkillAdapter(REPO_ROOT / "skills")
    summaries = reg.list_skill_summaries()
    ids = {s["skill_id"] for s in summaries}
    assert {"sql-quality-review", "metric-reconciliation"}.issubset(ids)

    matched_sql = reg.match_skills("请帮我做数仓 SQL 审查，检查粒度和去重")
    assert any(m["skill_id"] == "sql-quality-review" for m in matched_sql)

    matched_bi = reg.match_skills("Tableau 看板数值和底层对不上，做口径对账")
    assert any(m["skill_id"] == "metric-reconciliation" for m in matched_bi)

    content = reg.load_skill("sql-quality-review")
    assert "Grain & Deduplication" in content


def test_mcp_server_initialize_list_and_tool_calls() -> None:
    srv = OdaMcpServer(data_pool_dir=REPO_ROOT / "data_pool", skills_dir=REPO_ROOT / "skills")

    init_resp = srv.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init_resp["result"]["serverInfo"]["name"] == "open-data-agent-mcp"

    list_resp = srv.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    expected_tools = {
        "oda_recall_context",
        "oda_validate_sql",
        "oda_list_skills",
        "oda_load_skill",
    }
    assert expected_tools == tool_names

    # 1. Context recall via MCP
    recall_resp = srv.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "oda_recall_context", "arguments": {"query": "查昨天 DAU"}},
        }
    )
    recall_data = json.loads(recall_resp["result"]["content"][0]["text"])
    assert any(m["metric_id"] == "dau" for m in recall_data["metrics"])

    # 2. Unsafe SQL blocked via MCP L1 guardrails
    val_resp = srv.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "oda_validate_sql",
                "arguments": {"sql": "SELECT phone FROM dwd_trade_orders_d; DROP TABLE t1"},
            },
        }
    )
    val_data = json.loads(val_resp["result"]["content"][0]["text"])
    assert val_data["is_valid"] is False
    assert len(val_data["violations"]) > 0
