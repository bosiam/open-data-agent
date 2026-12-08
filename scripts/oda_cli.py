"""Interactive CLI & FastAPI launcher for Open Data Agent (supports GEMINI_API_KEY)."""

from __future__ import annotations

import argparse
import sys
import uuid
from pathlib import Path

from langgraph.types import Command
from oda_core.models import ReleaseDecision, UserRole
from oda_hub.app import build_runtime, create_app, load_dotenv_file
from oda_hub.in_process_client import PermissionDeniedError

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from seed_demo_warehouse import seed_demo_warehouse  # noqa: E402


def _ensure_demo_db(db_path: Path) -> Path:
    if not db_path.exists():
        seed_demo_warehouse(db_path)
    return db_path


def _handle_release_command(runtime, raw: str) -> None:
    if raw == "/releases":
        bundles = runtime.repo.list_release_bundles()
        if not bundles:
            print("  (No release bundles yet)")
        for b in bundles:
            print(f"  - {b.bundle_id} | status={b.status.value} | applicant={b.applicant_id}")
        return

    parts = raw.split(maxsplit=3)
    action = "approve" if parts[0] == "/approve" else "reject"
    if len(parts) < 3:
        print("Usage: /approve <bundle_id> <admin_id> [comment]")
        return
    bundle_id, approver_id = parts[1], parts[2]
    comment = parts[3] if len(parts) > 3 else ""
    try:
        updated = runtime.hub_client.decide_release(
            bundle_id,
            ReleaseDecision(
                approver_id=approver_id,
                approver_role=UserRole.ADMIN,
                decision=action,
                comment=comment,
            ),
        )
        resumed = runtime.agent.graph.invoke(
            Command(resume={"decision": action, "approver_id": approver_id, "comment": comment}),
            config={"configurable": {"thread_id": updated.thread_id}},
        )
        print(f"Agent> {resumed.get('final_answer', 'Resumed.')}")
    except PermissionDeniedError as exc:
        print(f"[403 {exc.code}] {exc}")
    except Exception as exc:
        print(f"[Error] {exc}")


def run_interactive_chat(
    provider: str | None = None,
    user_id: str = "u_alice",
    approval_mode: str = "bundled",
    sql_only: bool = False,
) -> None:
    load_dotenv_file(ROOT / ".env")
    demo_db = _ensure_demo_db(ROOT / "demo_warehouse.db")
    runtime = build_runtime(
        data_pool_dir=ROOT / "data_pool",
        warehouse_db_path=demo_db,
        runtime_db_path=ROOT / "oda_runtime.db",
        trace_log_path=ROOT / "oda_traces.jsonl",
        enable_llm=True,
        provider=provider,
    )
    session_id = f"cli_{uuid.uuid4().hex[:8]}"
    print("=" * 72)
    print(f"Open Data Agent CLI  |  LLM Mode: {runtime.llm_mode}  |  Session: {session_id}")
    print(
        "Commands: /releases | /approve <bundle_id> <admin_id> | /reject <id> <admin> <msg> | /quit"
    )
    print("=" * 72)

    while True:
        try:
            raw = input("\nYou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            break
        if not raw or raw in ("/quit", "/exit"):
            print("Bye!")
            break

        if raw == "/releases" or raw.startswith(("/approve ", "/reject ")):
            _handle_release_command(runtime, raw)
            continue

        thread_id = f"t_{uuid.uuid4().hex[:8]}"
        cfg = {"configurable": {"thread_id": thread_id}}
        out = runtime.agent.graph.invoke(
            {
                "session_id": session_id,
                "thread_id": thread_id,
                "user_id": user_id,
                "user_role": UserRole.USER.value,
                "approval_mode": approval_mode,
                "sql_only": sql_only,
                "raw_query": raw,
            },
            config=cfg,
        )

        # Handle inline sync interrupts (clarify / bind_datasource) and async release_gate
        while "__interrupt__" in out and out["__interrupt__"]:
            payload = out["__interrupt__"][0].value
            itype = payload.get("type")
            if itype == "clarify":
                print(f"Agent (Clarify)> {payload['question']}")
                ans = input("Clarify> ").strip()
                out = runtime.agent.graph.invoke(Command(resume=ans), config=cfg)
            elif itype == "bind_datasource":
                print(f"Agent (Bind DataSource)> {payload['question']}")
                ans = input("secret_ref (e.g. env://...)> ").strip()
                out = runtime.agent.graph.invoke(Command(resume=ans), config=cfg)
            else:
                bid = payload.get("bundle_id", "unknown")
                stage = payload.get("stage", "")
                owner = payload.get("approver_domain", "admin_owner")
                print(
                    f"Agent (Release Gate)> Pending approval: bundle_id={bid} "
                    f"stage={stage or 'bundled'} owner={owner}\n"
                    f"  Run: /approve {bid} u_bob   (or /reject {bid} u_bob <comment>)"
                )
                break
        else:
            if out.get("draft_sql"):
                print(f"  [SQL] {out['draft_sql']}")
            if out.get("chart_spec"):
                cs = out["chart_spec"]
                print(
                    f"  [Inline Chart] library={cs.get('library')} type={cs.get('chart_type')} "
                    f"x={cs.get('x_field')} y={cs.get('y_field')}"
                )
            qres = out.get("query_result", {})
            for row in qres.get("rows", [])[:10]:
                print(f"  {row}")
            print(f"Agent> {out.get('final_answer', '')}")


def run_server(host: str = "127.0.0.1", port: int = 8000, provider: str | None = None) -> None:
    import uvicorn

    load_dotenv_file(ROOT / ".env")
    demo_db = _ensure_demo_db(ROOT / "demo_warehouse.db")
    runtime = build_runtime(
        data_pool_dir=ROOT / "data_pool",
        warehouse_db_path=demo_db,
        runtime_db_path=ROOT / "oda_runtime.db",
        trace_log_path=ROOT / "oda_traces.jsonl",
        enable_llm=True,
        provider=provider,
    )
    app = create_app(runtime)
    print(
        f"Starting Open Data Agent FastAPI Gateway ({runtime.llm_mode}) on http://{host}:{port}/docs"
    )
    uvicorn.run(app, host=host, port=port)


def main() -> None:
    parser = argparse.ArgumentParser(description="Open Data Agent CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_chat = sub.add_parser("chat", help="Start interactive terminal chat")
    p_chat.add_argument("--provider", default=None, help="gemini | openai | dashscope | deepseek")
    p_chat.add_argument("--user", default="u_alice", help="Applicant user_id")
    p_chat.add_argument("--approval-mode", default="bundled", choices=["bundled", "staged"])
    p_chat.add_argument("--sql-only", action="store_true", help="Return validated SQL only")

    p_serve = sub.add_parser("serve", help="Start FastAPI Gateway with Swagger UI")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)
    p_serve.add_argument("--provider", default=None)

    args = parser.parse_args()
    if args.command == "chat":
        run_interactive_chat(
            provider=args.provider,
            user_id=args.user,
            approval_mode=args.approval_mode,
            sql_only=args.sql_only,
        )
    elif args.command == "serve":
        run_server(host=args.host, port=args.port, provider=args.provider)


if __name__ == "__main__":
    main()
