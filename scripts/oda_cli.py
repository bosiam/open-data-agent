"""Interactive CLI & FastAPI launcher for Open Data Agent (supports GEMINI_API_KEY)."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import uuid
from pathlib import Path

from langgraph.types import Command
from oda_adapters.mock_adapters import JsonlFileTracingAdapter
from oda_core.models import ReleaseDecision, UserRole
from oda_hub.app import build_runtime, create_app, load_dotenv_file
from oda_hub.in_process_client import PermissionDeniedError

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from seed_demo_warehouse import seed_demo_warehouse  # noqa: E402


def _sqlite_dir() -> Path:
    """Use local temp dir for SQLite when workspace is on UNC/WSL 9P (avoids file-lock errors)."""
    if str(ROOT).startswith("\\\\"):
        local_dir = Path(tempfile.gettempdir()) / "open-data-agent"
        local_dir.mkdir(parents=True, exist_ok=True)
        return local_dir
    return ROOT


def _ensure_demo_db(db_path: Path) -> Path:
    if not db_path.exists() or db_path.stat().st_size == 0:
        seed_demo_warehouse(db_path)
    return db_path


def _print_trace_summary(out: dict) -> str | None:
    trace_id = out.get("trace_id")
    trace_steps = out.get("execution_trace", [])
    if trace_steps:
        path_str = " -> ".join(s["node"] for s in trace_steps)
        total_ms = sum(float(s.get("latency_ms", 0.0)) for s in trace_steps)
        print(f"  [Trace {trace_id or '-'}] {path_str} ({total_ms:.1f} ms)")
    return str(trace_id) if trace_id else None


def _render_turn_output(out: dict) -> str | None:
    if out.get("draft_sql"):
        print(f"  [SQL] {out['draft_sql']}")
    if out.get("chart_spec"):
        cs = out["chart_spec"]
        print(
            f"  [Inline Chart] library={cs.get('library')} type={cs.get('chart_type')} "
            f"x={cs.get('x_field')} y={cs.get('y_field')}"
        )
    for row in out.get("query_result", {}).get("rows", [])[:10]:
        print(f"  {row}")
    tid = _print_trace_summary(out)
    print(f"Agent> {out.get('final_answer', '')}")
    return tid


def _handle_release_command(runtime, raw: str) -> str | None:
    if raw == "/releases":
        bundles = runtime.repo.list_release_bundles()
        if not bundles:
            print("  (No release bundles yet)")
        for b in bundles:
            print(f"  - {b.bundle_id} | status={b.status.value} | applicant={b.applicant_id}")
        return None

    parts = raw.split(maxsplit=3)
    action = "approve" if parts[0] == "/approve" else "reject"
    if len(parts) < 3:
        print("Usage: /approve <bundle_id> <admin_id> [comment]")
        return None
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
        tid = _print_trace_summary(resumed)
        print(f"Agent> {resumed.get('final_answer', 'Resumed.')}")
        return tid
    except PermissionDeniedError as exc:
        print(f"[403 {exc.code}] {exc}")
    except Exception as exc:
        print(f"[Error] {exc}")
    return None


def run_interactive_chat(
    provider: str | None = None,
    user_id: str = "u_alice",
    approval_mode: str = "bundled",
    sql_only: bool = False,
) -> None:
    load_dotenv_file(ROOT / ".env")
    db_dir = _sqlite_dir()
    demo_db = _ensure_demo_db(db_dir / "demo_warehouse.db")
    runtime = build_runtime(
        data_pool_dir=ROOT / "data_pool",
        warehouse_db_path=demo_db,
        runtime_db_path=db_dir / "oda_runtime.db",
        trace_log_path=ROOT / "oda_traces.jsonl",
        enable_llm=True,
        provider=provider,
    )
    session_id = f"cli_{uuid.uuid4().hex[:8]}"
    last_trace_id: str | None = None
    trace_log = ROOT / "oda_traces.jsonl"
    print("=" * 72)
    print(f"Open Data Agent CLI  |  LLM Mode: {runtime.llm_mode}  |  Session: {session_id}")
    print(
        "Commands: /trace [id] | /releases | /approve <id> <admin> | /reject <id> <admin> | /quit"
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

        if raw == "/trace" or raw.startswith("/trace "):
            parts = raw.split(maxsplit=1)
            tid = parts[1].strip() if len(parts) > 1 else last_trace_id
            run_trace_query(
                log_path=trace_log,
                trace_id=tid,
                session_id=None if tid else session_id,
                limit=30,
            )
            continue

        if raw == "/releases" or raw.startswith(("/approve ", "/reject ")):
            resumed_tid = _handle_release_command(runtime, raw)
            if resumed_tid:
                last_trace_id = resumed_tid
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
                last_trace_id = _print_trace_summary(out) or last_trace_id
                break
        else:
            last_trace_id = _render_turn_output(out) or last_trace_id


def run_server(host: str = "127.0.0.1", port: int = 8000, provider: str | None = None) -> None:
    import uvicorn

    load_dotenv_file(ROOT / ".env")
    db_dir = _sqlite_dir()
    demo_db = _ensure_demo_db(db_dir / "demo_warehouse.db")
    runtime = build_runtime(
        data_pool_dir=ROOT / "data_pool",
        warehouse_db_path=demo_db,
        runtime_db_path=db_dir / "oda_runtime.db",
        trace_log_path=ROOT / "oda_traces.jsonl",
        enable_llm=True,
        provider=provider,
    )
    app = create_app(runtime)
    print(
        f"Starting Open Data Agent FastAPI Gateway ({runtime.llm_mode}) on http://{host}:{port}/docs"
    )
    uvicorn.run(app, host=host, port=port)


def run_trace_query(
    log_path: Path,
    trace_id: str | None = None,
    session_id: str | None = None,
    limit: int = 30,
) -> None:
    tracer = JsonlFileTracingAdapter(log_path)
    entries = tracer.query_traces(trace_id=trace_id, session_id=session_id, limit=limit)
    print(JsonlFileTracingAdapter.format_trace_timeline(entries))


def main() -> None:
    parser = argparse.ArgumentParser(description="Open Data Agent CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_chat = sub.add_parser("chat", help="Start interactive terminal chat")
    p_chat.add_argument("--provider", default=None, help="gemini | openai | dashscope | deepseek")
    p_chat.add_argument("--proxy", default=None, help="HTTP/HTTPS proxy URL (e.g. http://127.0.0.1:7897)")
    p_chat.add_argument("--user", default="u_alice", help="Applicant user_id")
    p_chat.add_argument("--approval-mode", default="bundled", choices=["bundled", "staged"])
    p_chat.add_argument("--sql-only", action="store_true", help="Return validated SQL only")

    p_serve = sub.add_parser("serve", help="Start FastAPI Gateway with Swagger UI")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)
    p_serve.add_argument("--provider", default=None)
    p_serve.add_argument("--proxy", default=None, help="HTTP/HTTPS proxy URL (e.g. http://127.0.0.1:7897)")

    p_trace = sub.add_parser("trace", help="Query human-readable execution trace timelines")
    p_trace.add_argument("--log", default=str(ROOT / "oda_traces.jsonl"), help="Trace JSONL path")
    p_trace.add_argument("--trace-id", default=None, help="Filter by exact trace_id")
    p_trace.add_argument("--session-id", default=None, help="Filter by exact session_id")
    p_trace.add_argument("--last", type=int, default=30, help="Show last N spans")

    args = parser.parse_args()
    if getattr(args, "proxy", None):
        os.environ["HTTP_PROXY"] = args.proxy
        os.environ["HTTPS_PROXY"] = args.proxy
    if args.command == "chat":
        run_interactive_chat(
            provider=args.provider,
            user_id=args.user,
            approval_mode=args.approval_mode,
            sql_only=args.sql_only,
        )
    elif args.command == "serve":
        run_server(host=args.host, port=args.port, provider=args.provider)
    elif args.command == "trace":
        run_trace_query(
            log_path=Path(args.log),
            trace_id=args.trace_id,
            session_id=args.session_id,
            limit=args.last,
        )


if __name__ == "__main__":
    main()
