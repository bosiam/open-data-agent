"""L3 Integration tests for FastAPI Gateway (/health, /api/chat, /api/admin/releases, SoD)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from oda_hub.app import build_runtime, create_app


def _make_client(tmp_path: Path, seeded_env: tuple[Path, Path]) -> TestClient:
    pool_dir, demo_db = seeded_env
    runtime = build_runtime(
        data_pool_dir=pool_dir,
        warehouse_db_path=demo_db,
        runtime_db_path=tmp_path / "oda_runtime.db",
        trace_log_path=tmp_path / "traces.jsonl",
        enable_llm=False,
    )
    return TestClient(create_app(runtime))


def test_health_and_path_a_chat(tmp_path: Path, seeded_env: tuple[Path, Path]) -> None:
    client = _make_client(tmp_path, seeded_env)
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
    assert body["trace_id"].startswith("trace_")
    assert body["execution_path"] == [
        "intake",
        "query_enhance",
        "context_match",
        "complexity_check",
        "compile_or_draft",
        "guardrails",
        "execute_and_deliver",
        "archive_memory",
    ]

    tr_resp = client.get("/api/admin/traces", params={"trace_id": body["trace_id"]})
    assert tr_resp.status_code == 200
    tr_body = tr_resp.json()
    assert tr_body["count"] == len(body["execution_path"])
    assert [e["node"] for e in tr_body["entries"]] == body["execution_path"]
    assert all(str(e["payload"].get("summary", "")).strip() for e in tr_body["entries"])
    assert body["trace_id"] in tr_body["timeline"]


def test_release_gate_sod_and_resume_via_api(
    tmp_path: Path, seeded_env: tuple[Path, Path]
) -> None:
    client = _make_client(tmp_path, seeded_env)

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
