"""FastAPI Chat + Context Hub + Release Workbench Gateway for open-data-agent (MVP v0.1)."""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from langgraph.types import Command
from oda_adapters.local_adapters import (
    LocalFilesystemSkillAdapter,
    MockIngestionAdapter,
    MockMySqlCatalogAdapter,
    SqliteQueryAdapter,
)
from oda_adapters.mock_adapters import JsonlFileTracingAdapter, MockBIAdapter
from oda_adapters.otel_tracing import build_tracing_adapter
from oda_agent.graph import OpenDataAgentGraph
from oda_agent.model_router import BuiltinLangChainRouter, ModelTier
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_core.models import ContextRecallRequest, ReleaseDecision, UserRole
from pydantic import BaseModel, Field

from oda_hub.in_process_client import InProcessHubClient, PermissionDeniedError
from oda_hub.yaml_repository import YamlFileHubRepository


def load_dotenv_file(env_path: Path) -> None:
    """Zero-dependency .env loader so GEMINI_API_KEY / OPENAI_API_KEY work out of the box."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and value and not os.getenv(key):
            os.environ[key] = value


class ChatRequest(BaseModel):
    query: str = ""
    session_id: str = Field(default_factory=lambda: f"sess_{uuid.uuid4().hex[:8]}")
    thread_id: str | None = None
    user_id: str = "u_user_1"
    user_role: UserRole = UserRole.USER
    sql_only: bool = False
    approval_mode: Literal["bundled", "staged"] = "bundled"
    resume_clarify: str | None = None


class ChatResponse(BaseModel):
    session_id: str
    thread_id: str
    trace_id: str = ""
    status: str
    sop_path: str = ""
    sql: str = ""
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    answer: str = ""
    interrupt: dict[str, Any] | None = None
    bi_draft: dict[str, Any] = Field(default_factory=dict)
    chart_spec: dict[str, Any] = Field(default_factory=dict)
    execution_path: list[str] = Field(default_factory=list)
    execution_trace: list[dict[str, Any]] = Field(default_factory=list)
    llm_mode: str = "deterministic"


@dataclass
class GatewayRuntime:
    repo: YamlFileHubRepository
    hub_client: InProcessHubClient
    agent: OpenDataAgentGraph
    llm_mode: str


def build_runtime(
    data_pool_dir: str | Path,
    warehouse_db_path: str | Path,
    runtime_db_path: str | Path,
    trace_log_path: str | Path | None = None,
    enable_llm: bool = True,
    provider: str | None = None,
) -> GatewayRuntime:
    repo = YamlFileHubRepository(data_pool_dir)
    hub_client = InProcessHubClient(repo)
    query_port = SqliteQueryAdapter(warehouse_db_path)
    bi_port = MockBIAdapter()
    runtime_store = SqliteRuntimeStore(runtime_db_path)
    checkpointer = SqliteCheckpointSaver(runtime_db_path)
    tracer = build_tracing_adapter(trace_log_path) if trace_log_path else None

    chat_model = None
    tier_models: dict[ModelTier, Any] = {}
    llm_mode = "deterministic"
    if enable_llm:
        router = BuiltinLangChainRouter()
        cfg = router.resolve_config(provider=provider, tier="tier_fast")
        if cfg.api_key and cfg.provider != "ollama":
            tiers: tuple[ModelTier, ...] = ("tier_fast", "tier_sql", "tier_reasoning")
            tier_models = {
                t: router.get_chat_model(provider=cfg.provider, tier=t) for t in tiers
            }
            chat_model = tier_models["tier_fast"]
            llm_mode = f"{cfg.provider}:{cfg.model_name}"

    skills_dir = Path(data_pool_dir).resolve().parent / "skills"
    agent = OpenDataAgentGraph(
        hub_client=hub_client,
        query_port=query_port,
        bi_port=bi_port,
        ingestion_port=MockIngestionAdapter(),
        catalog_port=MockMySqlCatalogAdapter(),
        skill_registry=LocalFilesystemSkillAdapter(skills_dir),
        runtime_store=runtime_store,
        checkpointer=checkpointer,
        tracing_adapter=tracer,
        chat_model=chat_model,
        tier_models=tier_models,
    )
    return GatewayRuntime(repo=repo, hub_client=hub_client, agent=agent, llm_mode=llm_mode)


def create_app(runtime: GatewayRuntime | None = None) -> FastAPI:
    if runtime is None:
        root = Path.cwd()
        load_dotenv_file(root / ".env")
        data_pool = Path(os.getenv("ODA_DATA_POOL_DIR", root / "data_pool"))
        demo_db = Path(os.getenv("ODA_DEMO_WAREHOUSE_DB", root / "demo_warehouse.db"))
        runtime_db = Path(os.getenv("ODA_RUNTIME_DB_PATH", root / "oda_runtime.db"))
        trace_log = Path(os.getenv("ODA_TRACE_LOG_PATH", root / "oda_traces.jsonl"))
        runtime = build_runtime(data_pool, demo_db, runtime_db, trace_log)

    app = FastAPI(
        title="Open Data Agent Gateway",
        version="0.1.0",
        description="Unified Chat, Context Hub, and Release Workbench API (No Physical Delete).",
    )
    app.state.oda_runtime = runtime

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "llm_mode": runtime.llm_mode,
            "data_pool_dir": str(runtime.repo.root),
        }

    @app.post("/api/hub/context/recall")
    def recall_context(req: ContextRecallRequest) -> dict[str, Any]:
        return runtime.hub_client.recall_context(req).model_dump(mode="json")

    @app.post("/api/chat", response_model=ChatResponse)
    def chat(req: ChatRequest) -> ChatResponse:
        thread_id = req.thread_id or f"thread_{uuid.uuid4().hex[:8]}"
        trace_id = f"trace_{uuid.uuid4().hex[:10]}"
        cfg = runtime.agent.build_invoke_config(
            thread_id=thread_id,
            trace_id=trace_id,
            session_id=req.session_id,
            user_id=req.user_id,
        )

        if req.resume_clarify is not None:
            out = runtime.agent.graph.invoke(Command(resume=req.resume_clarify), config=cfg)
        else:
            out = runtime.agent.graph.invoke(
                {
                    "session_id": req.session_id,
                    "thread_id": thread_id,
                    "trace_id": trace_id,
                    "user_id": req.user_id,
                    "user_role": req.user_role.value,
                    "sql_only": req.sql_only,
                    "approval_mode": req.approval_mode,
                    "raw_query": req.query,
                },
                config=cfg,
            )

        trace_steps = out.get("execution_trace", [])
        exec_path = [s["node"] for s in trace_steps if "node" in s]
        actual_trace_id = out.get("trace_id", trace_id)

        if "__interrupt__" in out and out["__interrupt__"]:
            payload = out["__interrupt__"][0].value
            return ChatResponse(
                session_id=req.session_id,
                thread_id=thread_id,
                trace_id=actual_trace_id,
                status="awaiting_input",
                sop_path=out.get("sop_path", ""),
                interrupt=payload,
                answer=f"流程已挂起等待处理：{payload}",
                execution_path=exec_path,
                execution_trace=trace_steps,
                llm_mode=runtime.llm_mode,
            )

        qres = out.get("query_result", {})
        return ChatResponse(
            session_id=req.session_id,
            thread_id=thread_id,
            trace_id=actual_trace_id,
            status=out.get("status", "completed"),
            sop_path=out.get("sop_path", ""),
            sql=out.get("draft_sql", ""),
            rows=qres.get("rows", []),
            row_count=qres.get("row_count", 0),
            answer=out.get("final_answer", ""),
            bi_draft=out.get("bi_draft", {}),
            chart_spec=out.get("chart_spec", {}),
            execution_path=exec_path,
            execution_trace=trace_steps,
            llm_mode=runtime.llm_mode,
        )

    _register_admin_routes(app, runtime)
    return app


def _register_admin_routes(app: FastAPI, runtime: GatewayRuntime) -> None:
    @app.get("/api/admin/traces")
    def query_traces(
        trace_id: str | None = None,
        session_id: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        tracer = runtime.agent.tracing_adapter
        if tracer is None or not hasattr(tracer, "query_traces"):
            return {"count": 0, "entries": [], "timeline": "(tracing adapter disabled)"}
        entries = tracer.query_traces(trace_id=trace_id, session_id=session_id, limit=limit)
        timeline = JsonlFileTracingAdapter.format_trace_timeline(entries)
        return {"count": len(entries), "entries": entries, "timeline": timeline}

    @app.get("/api/admin/releases")
    def list_releases() -> list[dict[str, Any]]:
        return [b.model_dump(mode="json") for b in runtime.repo.list_release_bundles()]

    @app.post("/api/admin/releases/{bundle_id}/decision")
    def decide_release(bundle_id: str, decision: ReleaseDecision) -> dict[str, Any]:
        try:
            updated = runtime.hub_client.decide_release(bundle_id, decision)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionDeniedError as exc:
            raise HTTPException(
                status_code=403, detail={"code": exc.code, "message": str(exc)}
            ) from exc

        resumed = runtime.agent.graph.invoke(
            Command(
                resume={
                    "decision": decision.decision,
                    "approver_id": decision.approver_id,
                    "comment": decision.comment,
                }
            ),
            config={"configurable": {"thread_id": updated.thread_id}},
        )
        interrupt_payload = (
            resumed["__interrupt__"][0].value if resumed.get("__interrupt__") else None
        )
        graph_status = (
            "awaiting_input"
            if interrupt_payload is not None
            else resumed.get("status", "completed")
        )
        answer = (
            f"流程已推进并挂起等待下一阶段审批：{interrupt_payload}"
            if interrupt_payload is not None
            else resumed.get("final_answer", "")
        )
        return {
            "bundle": updated.model_dump(mode="json"),
            "graph_status": graph_status,
            "answer": answer,
            "interrupt": interrupt_payload,
        }
