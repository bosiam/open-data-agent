"""L3 Integration tests for FastAPI Gateway (/health, /api/chat, /api/admin/releases, SoD)."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from oda_hub.app import build_runtime, create_app

SEED_DIR = Path(__file__).resolve().parents[2] / "data_pool"
SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from seed_demo_warehouse import seed_demo_warehouse  # noqa: E402


def _make_client(tmp_path: Path) -> TestClient:
    pool_dir = tmp_path / "data_pool"
    shutil.copytree(SEED_DIR, pool_dir)
    demo_db = seed_demo_warehouse(tmp_path / "demo_warehouse.db")
    runtime = build_runtime(
        data_pool_dir=pool_dir,
        warehouse_db_path=demo_db,
        runtime_db_path=tmp_path / "oda_runtime.db",
        trace_log_path=tmp_path / "traces.jsonl",
        enable_llm=False,
    )
    return TestClient(create_app(runtime))


def test_health_and_path_a_chat(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    resp = client.post(
        "/api/chat",
        json={"query": "把最近 7 天每天的 DAU 导出给我", "user_id": "u_alice"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "completed"
    assert body["sop_path"] == "PATH_A"
    assert body["row_count"] == 7


def test_release_gate_sod_and_resume_via_api(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    # 1. Trigger Path B Release Bundle
    chat_resp = client.post(
        "/api/chat",
        json={
            "query": "给我做一个公开的销售日报看板，按区域、按渠道拆开看",
            "user_id": "u_alice",
        },
    )
    assert chat_resp.status_code == 200
    body = chat_resp.json()
    assert body["status"] == "awaiting_input"
    bundle_id = body["interrupt"]["bundle_id"]

    # 2. Verify pending bundle appears in /api/admin/releases
    releases = client.get("/api/admin/releases").json()
    assert any(b["bundle_id"] == bundle_id and b["status"] == "pending" for b in releases)

    # 3. Alice self-approval blocked with HTTP 403 SOD_VIOLATION
    sod_resp = client.post(
        f"/api/admin/releases/{bundle_id}/decision",
        json={"approver_id": "u_alice", "approver_role": "admin", "decision": "approve"},
    )
    assert sod_resp.status_code == 403
    assert sod_resp.json()["detail"]["code"] == "SOD_VIOLATION"

    # 4. Bob approves -> automatically resumes suspended LangGraph thread
    ok_resp = client.post(
        f"/api/admin/releases/{bundle_id}/decision",
        json={
            "approver_id": "u_bob",
            "approver_role": "admin",
            "decision": "approve",
            "comment": "Approved via API",
        },
    )
    assert ok_resp.status_code == 200
    ok_body = ok_resp.json()
    assert ok_body["bundle"]["status"] == "approved"
    assert ok_body["graph_status"] == "completed"
