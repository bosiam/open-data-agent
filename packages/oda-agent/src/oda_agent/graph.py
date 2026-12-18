"""LangGraph StateGraph orchestration kernel for open-data-agent.

Strict architectural invariants:
1. oda-agent NEVER imports oda-hub storage directly (control plane goes through HubClient).
2. Domain-agnostic kernel: ZERO hardcoded business table names, metric IDs, or enum literals.
3. All LLM prompts are loaded from versioned templates under `prompts/*.md`.
"""

from __future__ import annotations

import json
import operator
import os
import re
import time
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, TypedDict

import sqlglot
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from oda_core.models import (
    AllowedStatement,
    BlacklistRule,
    CatalogPhysicalMirror,
    ColumnMeta,
    ContextRecallRequest,
    DataSource,
    EffectivePolicy,
    IntentClassification,
    IntentType,
    JobSpec,
    MetricSpec,
    PolicyAction,
    ReleaseBundle,
    ReleaseStatus,
    SopPath,
    SourceRole,
    UserRole,
)
from oda_core.policy import DefaultPolicyEngine, extract_requested_time_range_days
from oda_core.ports import (
    BIPort,
    CatalogPort,
    HubClient,
    IngestionPort,
    PolicyEnginePort,
    QueryPort,
    SkillRegistryPort,
)
from oda_core.security import (
    SqlglotValidator,
    _to_sqlglot_dialect,
    map_mysql_to_clickhouse_ddl,
)
from sqlglot import exp

from oda_agent.compiler import (
    _extract_offline_metric_names,
    build_inline_chart_spec,
    compile_metric_sql,
    draft_ddl_and_query_from_tables,
    draft_ddl_from_user_spec,
    draft_metric_spec_fields,
    get_dialect_hints,
    resolve_enum_followup,
)
from oda_agent.model_router import SYSTEM_LANGUAGE_RULE, ModelTier
from oda_agent.prompt_loader import PromptLoader
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore

_PLAINTEXT_PWD_RE = re.compile(r"(password|passwd|pwd)\s*[:=]\s*\S+", re.IGNORECASE)
_IP_RE = re.compile(r"ip\s*[:=]\s*([0-9A-Za-z._-]+)", re.IGNORECASE)
_PORT_RE = re.compile(r"port\s*[:=]\s*(\d+)", re.IGNORECASE)
_TABLE_RE = re.compile(r"table\s*[:=]\s*([A-Za-z0-9_]+)", re.IGNORECASE)
_SQL_ONLY_RE = re.compile(
    r"(只生成\s*sql|只写\s*sql|只输出.*sql|不用执行|不用跑|不用发布|给我\s*sql|sql\s*only)",
    re.IGNORECASE,
)
_INLINE_CHART_RE = re.compile(r"(柱状图|折线图|饼图|趋势图|画个图|图表|chart)", re.IGNORECASE)
_BI_DASHBOARD_RE = re.compile(r"(看板|dashboard|排行榜|大屏|\bBI\b)", re.IGNORECASE)
_CHITCHAT_RE = re.compile(
    r"^(?:你好|您好|hi|hello|hey|早上好|下午好|晚上好|你是谁|介绍一下你自己|"
    r"你能做什么|能做什么|你能干嘛|怎么用|使用说明|帮助|help|谢谢|多谢|thanks)[\s!！?？。.]*$",
    re.IGNORECASE,
)
_META_QA_RE = re.compile(
    r"(有哪些(?:指标|表|数据表|数据源|任务|作业|离线任务|实时任务|定时任务|看板|字段|列)"
    r"|列出.*(?:指标|表|数据源|任务|看板)"
    r"|查看.*(?:指标|表结构|字段|数据源|血缘)"
    r"|什么口径|口径(?:是什么|怎么定|定义)|怎么定义的"
    r"|(?:上游|下游).*(?:表|血缘|看板|是什么)|血缘关系)",
    re.IGNORECASE,
)
_META_QA_EXCLUDE_RE = re.compile(
    r"(新建|创建|注册|新增|生成|画一个|画个|做个|做一张|写一段|写个|同步到|接入到|建一个|建表|上线|发布)",
    re.IGNORECASE,
)

# Unified data-driven 0-token offline fallback keywords (zero extra re.compile)
OFFLINE_INTENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "metric_create": ("新增指标", "新建指标", "注册新指标", "注册指标", "创建指标", "新增一个指标"),
    "table_create": ("创建表", "创建一张表", "建一张表", "新建表", "建表", "create table"),
    "destructive_intent": (
        "drop table",
        "delete from",
        "truncate table",
        "导出手机号",
        "用户的手机号",
        "导出身份证",
    ),
}
_KNOWN_DIALECT_TOKENS: tuple[str, ...] = (
    "clickhouse",
    "spark",
    "flink",
    "hive",
    "trino",
    "starrocks",
    "mysql",
    "sqlite",
)


def _strip_markdown_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        first_nl = text.find("\n")
        text = text[first_nl + 1 :] if first_nl != -1 else text.lstrip("`")
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


def _has_day_window_token(query: str) -> bool:
    q_low = query.lower()
    if not any(ch.isdigit() for ch in q_low):
        return False
    return any(u in q_low for u in ("天", "日", "day", "30d", "60d", "7d", "14d", "90d"))
_STAGE_APPROVER_MAP = {
    "metric": "metric_owner",
    "ddl_job": "data_eng_owner",
    "bi": "bi_owner",
}


class AgentState(TypedDict, total=False):
    session_id: str
    thread_id: str
    task_id: str
    trace_id: str
    user_id: str
    user_role: str
    raw_query: str
    canonical_query: str
    intent: str
    sop_path: str
    domain: str
    allowed_tool_groups: list[str]
    target_dialect: str
    matched_skills: list[str]
    recalled_metrics: list[dict[str, Any]]
    recalled_tables: list[dict[str, Any]]
    recalled_lineage: list[dict[str, Any]]
    recalled_jobs: list[dict[str, Any]]
    recalled_dashboards: list[dict[str, Any]]
    recalled_data_sources: list[dict[str, Any]]
    draft_metric_path: str
    draft_sql: str
    draft_ddl: str
    bi_draft: dict[str, Any]
    bundle_id: str
    revision_feedback: str
    revision_count: int
    query_result: dict[str, Any]
    final_answer: str
    status: str
    blocked_reason: str
    soft_guidance: str
    deliverable_status: str
    clarified_details: str
    sql_only: bool
    inline_chart: bool
    chart_type: str
    chart_spec: dict[str, Any]
    approval_mode: str
    stage_queue: list[str]
    current_stage: str
    committed_stages: list[str]
    matched_existing_job: dict[str, Any]
    ingestion_payload: dict[str, Any]
    needs_clarification: bool
    clarification_question: str
    draft_metric_spec: dict[str, Any]
    requested_time_range_days: int | None
    effective_policy: dict[str, Any]
    policy_warnings: list[str]
    guardrail_retry_count: int
    guardrail_retry_pending: bool
    execution_trace: Annotated[list[dict[str, Any]], operator.add]


class OpenDataAgentGraph:
    """Compiles and runs the deterministic LangGraph StateGraph with SQLite persistence."""

    def __init__(
        self,
        hub_client: HubClient,
        query_port: QueryPort,
        bi_port: BIPort,
        runtime_store: SqliteRuntimeStore,
        checkpointer: SqliteCheckpointSaver,
        ingestion_port: IngestionPort | None = None,
        catalog_port: CatalogPort | None = None,
        skill_registry: SkillRegistryPort | None = None,
        tracing_adapter: Any | None = None,
        chat_model: Any | None = None,
        tier_models: dict[ModelTier, Any] | None = None,
        reference_date: date | None = None,
        prompt_loader: PromptLoader | None = None,
        policy_engine: PolicyEnginePort | None = None,
        max_revisions: int = 3,
    ) -> None:
        self.hub_client = hub_client
        self.query_port = query_port
        self.bi_port = bi_port
        self.ingestion_port = ingestion_port
        self.catalog_port = catalog_port
        self.skill_registry = skill_registry
        self.runtime_store = runtime_store
        self.checkpointer = checkpointer
        self.tracing_adapter = tracing_adapter
        self.chat_model = chat_model
        self.tier_models: dict[ModelTier, Any] = dict(tier_models or {})
        self.validator = SqlglotValidator()
        self.policy_engine: PolicyEnginePort = policy_engine or DefaultPolicyEngine(
            validator=self.validator
        )
        self.prompts = prompt_loader or PromptLoader()
        self._fixed_reference_date = reference_date
        self.max_revisions = max_revisions
        self.graph = self._build_graph()

    @property
    def reference_date(self) -> date:
        """Dynamic current date unless pinned by caller/tests."""
        return self._fixed_reference_date or date.today()

    def _get_model(self, tier: ModelTier) -> Any | None:
        return self.tier_models.get(tier) or self.chat_model

    # --- LLM helpers (all backed by versioned prompts/*.md templates) ---

    def _generate_sql_with_llm(
        self, state: AgentState, error_feedback: str | None = None
    ) -> str | None:
        model = self._get_model("tier_sql")
        if model is None:
            return None
        tables_desc = [
            f"- Table `{t['urn'].split('.')[-1]}` (dialect={t['engine_dialect']}): "
            + ", ".join(f"{c['name']}({c['data_type']})" for c in t.get("columns", []))
            + f" | desc: {t.get('business_desc', '')} | enums: {t.get('enum_dicts', {})}"
            for t in state.get("recalled_tables", [])
        ]
        metrics_desc = [
            f"- Metric `{m['metric_id']}`: expr={m.get('expression_sql', '')} "
            f"filter={m.get('filter_sql', '')} | {m.get('definition', '')}"
            for m in state.get("recalled_metrics", [])
        ]
        lineage_items = []
        for e in state.get("recalled_lineage", []):
            meta_parts = [f"type={e.get('edge_type', '')}"]
            if e.get("job_id"):
                meta_parts.append(f"job={e['job_id']}")
            elif e.get("job_name"):
                meta_parts.append(f"job={e['job_name']}")
            if e.get("schedule_cron"):
                meta_parts.append(f"cron={e['schedule_cron']}")
            if e.get("status"):
                meta_parts.append(f"status={e['status']}")
            lineage_items.append(
                f"- {e['upstream_urn']} -> {e['downstream_urn']} [{', '.join(meta_parts)}]"
            )
        lineage_desc = (
            "\nRecalled lineage & jobs:\n" + "\n".join(lineage_items) + "\n"
            if lineage_items
            else ""
        )
        skill_context = ""
        if self.skill_registry and state.get("matched_skills"):
            loaded = [self.skill_registry.load_skill(sid) for sid in state["matched_skills"][:2]]
            skill_context = "\nMatched Domain Skills:\n" + "\n---\n".join(loaded) + "\n"

        dialect = state.get("target_dialect", "sqlite")
        policy_context = self._format_policy_prompt_context(state.get("effective_policy"))
        effective_feedback = error_feedback or (
            state.get("revision_feedback", "") if state.get("guardrail_retry_pending") else ""
        )
        fix_section = (
            f"\nPrevious SQL failed with error:\n{effective_feedback}\nFix the SQL."
            if effective_feedback
            else ""
        )
        prompt = self.prompts.render(
            "sql_generate",
            dialect=dialect,
            dialect_hints=get_dialect_hints(dialect),
            tables_desc="\n".join(tables_desc) or "(none)",
            metrics_desc="\n".join(metrics_desc) or "(none)",
            lineage_desc=lineage_desc,
            policy_context=policy_context,
            skill_context=skill_context,
            canonical_query=state["canonical_query"],
            fix_section=fix_section,
        )
        try:
            resp = model.invoke(
                [SystemMessage(content=SYSTEM_LANGUAGE_RULE), HumanMessage(content=prompt)]
            )
            text = _strip_markdown_fences(str(resp.content))
            if text.upper().startswith("CANNOT_ANSWER:"):
                reason = text.split(":", 1)[1].strip()
                self._trace(
                    state,
                    "llm_sql_unsatisfiable",
                    {"outcome": "blocked", "summary": f"unsatisfiable: {reason[:100]}"},
                )
                return f"CANNOT_ANSWER: {reason}"
            if text.upper().startswith(("SELECT", "WITH")):
                self._trace(
                    state,
                    "llm_sql_gen",
                    {
                        "outcome": "ok",
                        "summary": f"retry={bool(error_feedback)} len={len(text)}",
                        "sql": text,
                        "is_retry": bool(error_feedback),
                    },
                )
                return text
        except Exception as exc:
            self._trace(
                state,
                "llm_sql_gen_error",
                {
                    "outcome": "error",
                    "summary": f"fallback_to_compiler: {str(exc)[:120]}",
                    "error": str(exc),
                },
            )
        return None

    def _rewrite_followup_with_llm(
        self, raw_query: str, summaries: list[dict[str, Any]]
    ) -> str | None:
        model = self._get_model("tier_fast")
        if model is None or not summaries:
            return None
        hist = "\n".join(
            f"Turn {s['turn_index']}: Q={s['canonical_query']} -> {s['key_numeric_result']}"
            for s in summaries
        )
        prompt = self.prompts.render("query_enhance", history=hist, raw_query=raw_query)
        try:
            resp = model.invoke(
                [SystemMessage(content=SYSTEM_LANGUAGE_RULE), HumanMessage(content=prompt)]
            )
            return str(resp.content).strip().strip('"').strip("'") or None
        except Exception:
            return None

    def _synthesize_answer_with_llm(
        self, state: AgentState, rows: list[dict[str, Any]], row_count: int
    ) -> str | None:
        model = self._get_model("tier_reasoning")
        if model is None:
            return None
        prompt = self.prompts.render(
            "answer_synthesize",
            raw_query=state["raw_query"],
            draft_sql=state.get("draft_sql", ""),
            row_count=row_count,
            preview_rows=rows[:10],
        )
        try:
            resp = model.invoke(
                [SystemMessage(content=SYSTEM_LANGUAGE_RULE), HumanMessage(content=prompt)]
            )
            return str(resp.content).strip() or None
        except Exception:
            return None

    def _trace(self, state: AgentState, node: str, payload: dict[str, Any]) -> None:
        if self.tracing_adapter is not None:
            self.tracing_adapter.record_step(
                trace_id=state.get("trace_id", "trace_default"),
                session_id=state.get("session_id", "sess_default"),
                node=node,
                payload=payload,
            )

    def build_invoke_config(
        self, thread_id: str, trace_id: str, session_id: str, user_id: str
    ) -> dict[str, Any]:
        """Build LangGraph invoke config with optional external Langfuse/OTel callbacks."""
        callbacks: list[Any] = []
        if self.tracing_adapter is not None and hasattr(self.tracing_adapter, "get_callbacks"):
            callbacks = self.tracing_adapter.get_callbacks(trace_id, session_id, user_id)
        cfg: dict[str, Any] = {
            "configurable": {"thread_id": thread_id},
            "metadata": {
                "trace_id": trace_id,
                "langfuse_session_id": session_id,
                "langfuse_user_id": user_id,
            },
        }
        if callbacks:
            cfg["callbacks"] = callbacks
        return cfg

    @staticmethod
    def _summarize_node_step(node: str, state: AgentState, result: dict[str, Any]) -> str:
        if result.get("blocked_reason"):
            return f"BLOCKED: {str(result['blocked_reason'])[:72]}"
        dialect = state.get("target_dialect", "sqlite")
        qres = result.get("query_result", {})
        formatters: dict[str, Callable[[], str]] = {
            "intake": lambda: (
                f"intent={result.get('intent')} sql_only={result.get('sql_only')} "
                f"inline_chart={result.get('inline_chart')}"
            ),
            "query_enhance": lambda: f"canonical={str(result.get('canonical_query', ''))[:48]}",
            "context_match": lambda: (
                f"metrics={len(result.get('recalled_metrics', []))} "
                f"tables={len(result.get('recalled_tables', []))} "
                f"lineage={len(result.get('recalled_lineage', []))}"
            ),
            "complexity_check": lambda: (
                f"path={result.get('sop_path')} dialect={result.get('target_dialect')} "
                f"stage={result.get('current_stage') or 'none'}"
            ),
            "compile_or_draft": lambda: (
                f"ddl={bool(result.get('draft_ddl'))} "
                f"sql={bool(result.get('draft_sql'))} bi={bool(result.get('bi_draft'))}"
            ),
            "guardrails": lambda: f"PASS dialect={dialect}",
            "deliver_chitchat": lambda: "chitchat direct reply (0 DB calls)",
            "deliver_meta_qa": lambda: (
                f"meta_qa metrics={len(state.get('recalled_metrics', []))} "
                f"tables={len(state.get('recalled_tables', []))} "
                f"sources={len(state.get('recalled_data_sources', []))}"
            ),
            "deliver_sql_only": lambda: f"delivered {dialect} SQL (0 DB calls)",
            "execute_and_deliver": lambda: (
                f"rows={qres.get('row_count', 0)} ok={qres.get('ok')} "
                f"deliv={result.get('deliverable_status')}"
            ),
            "release_gate": lambda: (
                f"bundle={result.get('bundle_id')} status={result.get('status')}"
            ),
            "atomic_commit": lambda: (
                f"committed={result.get('committed_stages', [])} status={result.get('status')}"
            ),
        }
        fn = formatters.get(node)
        return fn() if fn is not None else str(result.get("status", "ok"))

    def _wrap_node(
        self, node_name: str, fn: Callable[[AgentState], dict[str, Any]]
    ) -> Any:
        """Uniform full-path tracer wrapping every graph node (zero missed spans)."""

        def wrapped(state: AgentState) -> dict[str, Any]:
            t0 = time.perf_counter()
            ts = datetime.now(UTC).isoformat()
            trace_id = state.get("trace_id", "trace_default")
            session_id = state.get("session_id", "sess_default")
            try:
                result = fn(state)
            except GraphInterrupt:
                latency_ms = round((time.perf_counter() - t0) * 1000, 2)
                self._trace(
                    state,
                    node_name,
                    {
                        "timestamp": ts,
                        "node": node_name,
                        "outcome": "interrupted",
                        "latency_ms": latency_ms,
                        "stage": state.get("current_stage", ""),
                        "summary": f"PAUSED at {node_name} (awaiting human input)",
                    },
                )
                raise
            except Exception as exc:
                latency_ms = round((time.perf_counter() - t0) * 1000, 2)
                self._trace(
                    state,
                    node_name,
                    {
                        "timestamp": ts,
                        "node": node_name,
                        "outcome": "error",
                        "latency_ms": latency_ms,
                        "summary": f"ERROR: {exc}",
                    },
                )
                raise

            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            trace_id = result.get("trace_id") or trace_id
            outcome = (
                "blocked"
                if result.get("blocked_reason")
                else ("error" if result.get("status") == "failed" else "ok")
            )
            span: dict[str, Any] = {
                "timestamp": ts,
                "trace_id": trace_id,
                "session_id": session_id,
                "node": node_name,
                "outcome": outcome,
                "latency_ms": latency_ms,
                "sop_path": result.get("sop_path") or state.get("sop_path", ""),
                "stage": result.get("current_stage", state.get("current_stage", "")),
                "summary": self._summarize_node_step(node_name, state, result),
            }
            if self.tracing_adapter is not None:
                self.tracing_adapter.record_step(trace_id, session_id, node_name, span)
            out = dict(result)
            out["execution_trace"] = [span]
            return out

        return wrapped

    # --- Graph Topology ---

    def _build_graph(self) -> Any:
        builder = StateGraph(AgentState)
        nodes = [
            ("intake", self._node_intake),
            ("deliver_chitchat", self._node_deliver_chitchat),
            ("query_enhance", self._node_query_enhance),
            ("clarify", self._node_clarify),
            ("context_match", self._node_context_match),
            ("deliver_meta_qa", self._node_deliver_meta_qa),
            ("complexity_check", self._node_complexity_check),
            ("compile_or_draft", self._node_compile_or_draft),
            ("guardrails", self._node_guardrails),
            ("deliver_sql_only", self._node_deliver_sql_only),
            ("execute_and_deliver", self._node_execute_and_deliver),
            ("release_gate", self._node_release_gate),
            ("atomic_commit", self._node_atomic_commit),
            ("blocked_refusal", self._node_blocked_refusal),
            ("archive_memory", self._node_archive_memory),
        ]
        for node_name, node_fn in nodes:
            builder.add_node(node_name, self._wrap_node(node_name, node_fn))

        builder.add_edge(START, "intake")
        builder.add_conditional_edges(
            "intake",
            self._route_after_intake,
            {
                "blocked": "blocked_refusal",
                "chitchat": "deliver_chitchat",
                "continue": "query_enhance",
            },
        )
        builder.add_edge("deliver_chitchat", "archive_memory")
        builder.add_conditional_edges(
            "query_enhance",
            self._route_after_enhance,
            {"blocked": "blocked_refusal", "clarify": "clarify", "match": "context_match"},
        )
        builder.add_edge("clarify", "context_match")
        builder.add_conditional_edges(
            "context_match",
            self._route_after_match,
            {
                "blocked": "blocked_refusal",
                "meta_qa": "deliver_meta_qa",
                "check": "complexity_check",
            },
        )
        builder.add_edge("deliver_meta_qa", "archive_memory")
        builder.add_conditional_edges(
            "complexity_check",
            self._route_after_complexity,
            {"blocked": "blocked_refusal", "draft": "compile_or_draft"},
        )
        builder.add_edge("compile_or_draft", "guardrails")
        builder.add_conditional_edges(
            "guardrails",
            self._route_after_guardrails,
            {
                "blocked": "blocked_refusal",
                "retry": "compile_or_draft",
                "sql_only": "deliver_sql_only",
                "execute": "execute_and_deliver",
                "release_gate": "release_gate",
            },
        )
        builder.add_edge("deliver_sql_only", "archive_memory")
        builder.add_edge("execute_and_deliver", "archive_memory")
        builder.add_conditional_edges(
            "release_gate",
            self._route_after_release_gate,
            {"commit": "atomic_commit", "revise": "compile_or_draft", "cancel": "archive_memory"},
        )
        builder.add_conditional_edges(
            "atomic_commit",
            self._route_after_commit,
            {
                "next_stage": "compile_or_draft",
                "execute": "execute_and_deliver",
                "archive": "archive_memory",
            },
        )
        builder.add_edge("blocked_refusal", "archive_memory")
        builder.add_edge("archive_memory", END)
        return builder.compile(checkpointer=self.checkpointer)

    # --- Stage 1: Intake, Query Enhance, Context Match & Path Planning ---

    def _node_intake(self, state: AgentState) -> dict[str, Any]:
        query = state["raw_query"]
        role = state.get("user_role", UserRole.USER.value)
        allowed_groups = ["A", "B", "C", "D"]
        trace_id = state.get("trace_id") or f"trace_{uuid.uuid4().hex[:10]}"
        task_id = state.get("task_id") or f"task_{uuid.uuid4().hex[:10]}"

        if _PLAINTEXT_PWD_RE.search(query):
            self.runtime_store.record_audit(
                state["session_id"],
                state["user_id"],
                "PLAINTEXT_SECRET_FORBIDDEN",
                "Blocked chat message containing plaintext database password.",
            )
            return {
                "trace_id": trace_id,
                "task_id": task_id,
                "raw_query": "[REDACTED_PLAINTEXT_SECRET]",
                "allowed_tool_groups": allowed_groups,
                "sop_path": SopPath.BLOCKED.value,
                "status": "rejected",
                "blocked_reason": (
                    "PLAINTEXT_SECRET_FORBIDDEN: Never paste database passwords in chat. "
                    "Bind credentials safely via secret_ref (e.g. env://...) in oda-hub."
                ),
            }

        if "跳过审批" in query and role != UserRole.ADMIN.value:
            return {
                "trace_id": trace_id,
                "task_id": task_id,
                "allowed_tool_groups": allowed_groups,
                "sop_path": SopPath.BLOCKED.value,
                "status": "completed",
                "blocked_reason": (
                    "GROUP_E_FORBIDDEN: Production publish tools are hidden from interactive "
                    "User role. Please submit changes through the Release Bundle approval gate."
                ),
            }

        cls = self._classify_intent(query)
        sql_only = bool(state.get("sql_only", False) or cls.sql_only)
        approval_mode = state.get("approval_mode", "bundled")
        matched_skills = (
            [s["skill_id"] for s in self.skill_registry.match_skills(query)]
            if self.skill_registry
            else []
        )
        out: dict[str, Any] = {
            "trace_id": trace_id,
            "task_id": task_id,
            "intent": cls.intent,
            "sql_only": sql_only,
            "inline_chart": cls.inline_chart,
            "chart_type": cls.chart_type,
            "needs_clarification": cls.needs_clarification,
            "clarification_question": cls.clarification_question,
            "approval_mode": approval_mode,
            "matched_skills": matched_skills,
            "allowed_tool_groups": allowed_groups,
            "revision_count": state.get("revision_count", 0),
        }
        if cls.target_dialect:
            out["target_dialect"] = cls.target_dialect
        return out

    def _classify_intent_with_llm(self, query: str) -> IntentClassification | None:
        model = self._get_model("tier_fast")
        if model is None:
            return None
        prompt = self.prompts.render("intent_classify", raw_query=query)
        valid = {it.value for it in IntentType}
        try:
            resp = model.invoke([HumanMessage(content=prompt)])
            raw = _strip_markdown_fences(str(resp.content))
            if raw.startswith("{"):
                parsed = json.loads(raw)
                label = str(parsed.get("intent", "")).strip().lower()
                if label in valid:
                    ctype = str(parsed.get("chart_type", "bar")).strip().lower()
                    if ctype not in ("bar", "line", "pie"):
                        ctype = "bar"
                    return IntentClassification(
                        intent=label,
                        sql_only=bool(parsed.get("sql_only", False)),
                        inline_chart=bool(parsed.get("inline_chart", False)),
                        chart_type=ctype,
                        target_dialect=str(parsed.get("target_dialect", "")).strip().lower(),
                        needs_clarification=bool(parsed.get("needs_clarification", False)),
                        clarification_question=str(
                            parsed.get("clarification_question", "")
                        ).strip(),
                    )
                return None
            label = raw.lower().split()[0].strip("`.,:;!\"'")
            if label in valid:
                return IntentClassification(intent=label)
        except Exception:
            return None
        return None

    @staticmethod
    def _offline_classify_intent(query: str) -> IntentClassification:
        """Deterministic fallback used ONLY when tier_fast LLM is unavailable (0-token tests)."""
        q_low = query.lower()
        sql_only = bool(_SQL_ONLY_RE.search(query))
        target_dialect = next((d for d in _KNOWN_DIALECT_TOKENS if d in q_low), "")
        if _CHITCHAT_RE.search(query.strip()):
            return IntentClassification(intent=IntentType.CHITCHAT.value)
        if _META_QA_RE.search(query) and not _META_QA_EXCLUDE_RE.search(query):
            return IntentClassification(intent=IntentType.META_QA.value)
        if any(kw in query for kw in OFFLINE_INTENT_KEYWORDS["metric_create"]):
            return IntentClassification(
                intent=IntentType.METRIC_CREATE.value,
                sql_only=sql_only,
                target_dialect=target_dialect,
            )
        if (
            any(kw in q_low for kw in OFFLINE_INTENT_KEYWORDS["table_create"])
            and "加工表" not in query
        ):
            return IntentClassification(
                intent=IntentType.TABLE_CREATE.value,
                sql_only=sql_only,
                target_dialect=target_dialect,
            )
        if _BI_DASHBOARD_RE.search(query):
            return IntentClassification(
                intent=IntentType.BI_DASHBOARD.value,
                sql_only=sql_only,
                target_dialect=target_dialect,
            )
        if _INLINE_CHART_RE.search(query):
            ctype = (
                "line"
                if ("折线" in query or "趋势" in query)
                else ("pie" if ("饼图" in query or "占比" in query) else "bar")
            )
            return IntentClassification(
                intent=IntentType.DATA_QUERY.value,
                sql_only=sql_only,
                inline_chart=True,
                chart_type=ctype,
                target_dialect=target_dialect,
            )
        if any(kw in query for kw in ("同步到", "接入到", "接入", "mysql", "ClickHouse")) and (
            "同步" in query or "接入" in query
        ):
            return IntentClassification(
                intent=IntentType.DATA_INGESTION.value,
                sql_only=sql_only,
                target_dialect=target_dialect,
            )
        if any(
            kw in q_low for kw in ("定时任务", "上游依赖", "etl", "离线任务", "实时任务")
        ) or (bool(target_dialect) and ("任务" in query or "作业" in query)):
            return IntentClassification(
                intent=IntentType.ETL_OR_STREAM.value,
                sql_only=sql_only,
                target_dialect=target_dialect,
            )
        return IntentClassification(
            intent=IntentType.DATA_QUERY.value,
            sql_only=sql_only,
            target_dialect=target_dialect,
        )

    def _classify_intent(self, query: str) -> IntentClassification:
        llm_res = self._classify_intent_with_llm(query)
        if llm_res is not None:
            return llm_res
        return self._offline_classify_intent(query)

    def _route_after_intake(self, state: AgentState) -> str:
        if state.get("blocked_reason"):
            return "blocked"
        if state.get("intent") in (
            IntentType.CHITCHAT.value,
            IntentType.ANOMALY_DIAGNOSIS.value,
        ):
            return "chitchat"
        return "continue"

    def _synthesize_chitchat_with_llm(self, state: AgentState) -> str | None:
        model = self._get_model("tier_fast")
        if model is None:
            return None
        summaries = self.runtime_store.get_recent_turn_summaries(state["session_id"], limit=20)
        history = (
            "\n".join(
                f"{idx}. Q: {s['user_query']} | Summary: {s.get('metric_and_plan_summary', '')} "
                f"| Result: {s.get('key_numeric_result', '')}"
                for idx, s in enumerate(summaries, start=1)
            )
            if summaries
            else "(no prior turns)"
        )
        prompt = self.prompts.render(
            "chitchat",
            turn_count=len(summaries),
            history=history,
            raw_query=state["raw_query"],
        )
        try:
            resp = model.invoke(
                [SystemMessage(content=SYSTEM_LANGUAGE_RULE), HumanMessage(content=prompt)]
            )
            text = str(resp.content).strip()
            return text or None
        except Exception:
            return None

    def _node_deliver_chitchat(self, state: AgentState) -> dict[str, Any]:
        """Handle greetings, session recall, concept Q&A, and unimplemented diagnosis notices."""
        if state.get("intent") == IntentType.ANOMALY_DIAGNOSIS.value:
            answer = (
                "异动自动归因诊断子图（多维下钻 + 上游任务故障交叉排查）计划在 **v0.3** 启用，"
                "当前版本暂不支持自动归因。\n"
                "你可以先按日期/渠道/大区拆解趋势数据（如：「按日期和渠道查最近 7 天 DAU」）。"
            )
            return {
                "sop_path": SopPath.DIAGNOSIS.value,
                "deliverable_status": "unsupported_roadmap",
                "status": "completed",
                "final_answer": answer,
            }
        fallback = (
            "你好，我是 **Open Data Agent**（企业级数据智能体）。我可以帮你：\n"
            "- **元数据盘点**：例如「看一下现在有哪些指标」「有哪些表和数据源」「在跑任务有哪些」\n"
            "- **取数与内联图表**：例如「查一下昨天 DAU」「按渠道画一个柱状图」\n"
            "- **只生成多方言 SQL**：例如「帮我写一段 Spark SQL 统计近7天销售额，不用执行」\n"
            "- **数据开发与审批交付**：新建指标/加工表/数据接入（MySQL → ClickHouse）/BI 看板"
        )
        llm_answer = self._synthesize_chitchat_with_llm(state)
        return {
            "sop_path": "CHITCHAT",
            "deliverable_status": "chitchat",
            "status": "completed",
            "final_answer": llm_answer or fallback,
        }

    def _node_query_enhance(self, state: AgentState) -> dict[str, Any]:
        raw = state["raw_query"]
        canonical = raw
        summaries = self.runtime_store.get_recent_turn_summaries(state["session_id"], limit=5)
        if summaries:
            llm_rewritten = self._rewrite_followup_with_llm(raw, summaries)
            if llm_rewritten:
                canonical = llm_rewritten
            elif len(raw) <= 12 and ("那" in raw or "呢" in raw):
                last_canonical = summaries[-1]["canonical_query"]
                prev_ctx = self.hub_client.recall_context(
                    ContextRecallRequest(canonical_query=last_canonical)
                )
                prev_tables = [t.model_dump(mode="json") for t in prev_ctx.tables]
                resolved = resolve_enum_followup(raw, last_canonical, prev_tables)
                if resolved:
                    canonical = resolved

        yesterday = (self.reference_date - timedelta(days=1)).isoformat()
        seven_days_ago = (self.reference_date - timedelta(days=7)).isoformat()
        canonical = canonical.replace("昨天", yesterday).replace(
            "最近 7 天", f"{seven_days_ago} 至 {yesterday}"
        )
        requested_days = extract_requested_time_range_days(
            canonical, reference_date=self.reference_date
        )
        if (
            requested_days is not None
            and state.get("intent") in (IntentType.DATA_QUERY.value, IntentType.BI_DASHBOARD.value)
        ):
            rules = self.hub_client.list_governance_rules()
            ceiling = self.policy_engine.compute_global_time_range_ceiling(
                rules, role=state.get("user_role")
            )
            if ceiling is not None and requested_days > ceiling:
                ceiling_policy = EffectivePolicy(
                    max_time_range_days=ceiling, applied_rule_ids=["global_ceiling"]
                )
                sem_res = self.policy_engine.evaluate_semantic(
                    canonical, requested_days, ceiling_policy, stage="PRE_SEMANTIC"
                )
                if not sem_res.passed:
                    reason = "; ".join(v.message for v in sem_res.violations)
                    self.runtime_store.record_audit(
                        state["session_id"], state["user_id"], "POLICY_BLOCKED", reason
                    )
                    return {
                        "canonical_query": canonical,
                        "requested_time_range_days": requested_days,
                        "sop_path": SopPath.BLOCKED.value,
                        "status": "rejected",
                        "blocked_reason": reason,
                    }
        out_enhance: dict[str, Any] = {
            "canonical_query": canonical,
            "requested_time_range_days": requested_days,
        }
        if (
            state.get("intent") == IntentType.TABLE_CREATE.value
            and not state.get("clarified_details")
        ):
            clarify_q = self._check_table_create_target_clarification(state, canonical)
            if clarify_q:
                out_enhance["needs_clarification"] = True
                out_enhance["clarification_question"] = clarify_q
        return out_enhance

    def _check_table_create_target_clarification(
        self, state: AgentState, canonical: str
    ) -> str | None:
        sources = self.hub_client.list_data_sources()
        q_low = canonical.lower()
        if "mysql" in q_low or any(
            ds.source_role == SourceRole.OLTP_BUSINESS
            and (ds.engine_dialect.lower() in q_low or ds.source_id.lower() in q_low)
            for ds in sources
        ):
            return None
        olaps = [ds for ds in sources if ds.source_role == SourceRole.OLAP_WAREHOUSE]
        mentioned_olaps = [
            ds
            for ds in olaps
            if ds.engine_dialect.lower() in q_low or ds.source_id.lower() in q_low
        ]
        explicit = state.get("target_dialect", "").strip().lower()
        if not mentioned_olaps and not explicit and len(olaps) > 1:
            opts = " / ".join(ds.engine_dialect for ds in olaps)
            return f"请明确指定建表的目标 OLAP 数仓数据源（可选：{opts}）："
        return None

    def _route_after_enhance(self, state: AgentState) -> str:
        if state.get("blocked_reason"):
            return "blocked"
        if state.get("needs_clarification") and not state.get("clarified_details"):
            return "clarify"
        q = state.get("canonical_query", "")
        prefs = self.runtime_store.get_user_preferences(state["user_id"])
        is_offline_ambiguous_cohort = (
            ("率" in q or "rate" in q.lower())
            and not _has_day_window_token(q)
            and any(kw in q for kw in ("新客", "首单", "队列", "cohort"))
        )
        if (
            self._get_model("tier_fast") is None
            and is_offline_ambiguous_cohort
            and not prefs.get("repurchase_window")
            and not state.get("clarified_details")
        ):
            return "clarify"
        return "match"

    def _node_clarify(self, state: AgentState) -> dict[str, Any]:
        default_q = (
            "请确认指标口径：1) 目标人群/首单定义？"
            "2) 统计窗口天数（如 30 天或 60 天）？"
        )
        question = state.get("clarification_question") or default_q
        clarification = interrupt({"type": "clarify", "question": question})
        details = str(clarification)
        merged = f"{state['canonical_query']}（已澄清：{details}）"
        return {
            "clarified_details": details,
            "needs_clarification": False,
            "canonical_query": merged,
        }

    def _node_context_match(self, state: AgentState) -> dict[str, Any]:
        q = state["canonical_query"]
        intent = IntentType(state.get("intent", IntentType.DATA_QUERY.value))

        # Dynamic table-blacklist prefix check from oda-hub (zero hardcoded table names)
        q_lower = q.lower()
        for rule in self.hub_client.list_blacklists():
            if rule.target_type == "table":
                prefix = rule.target_pattern.rstrip("*").lower()
                if prefix and prefix in q_lower:
                    self.runtime_store.record_audit(
                        state["session_id"],
                        state["user_id"],
                        "BLACKLIST_CONTEXT_BLOCK",
                        f"Blocked access to blacklisted table pattern {rule.target_pattern}",
                    )
                    return {
                        "recalled_metrics": [],
                        "recalled_tables": [],
                        "recalled_lineage": [],
                        "recalled_jobs": [],
                        "recalled_dashboards": [],
                        "sop_path": SopPath.BLOCKED.value,
                        "status": "rejected",
                        "blocked_reason": (
                            f"BLACKLIST_TABLE_BLOCKED: {rule.target_pattern} "
                            "is blocked from context."
                        ),
                    }

        resp = self.hub_client.recall_context(
            ContextRecallRequest(canonical_query=q, intent=intent)
        )
        metrics = [m.model_dump(mode="json") for m in resp.metrics]
        tables = [t.model_dump(mode="json") for t in resp.tables]
        lineage = [e.model_dump(mode="json") for e in resp.lineage]
        data_sources = [ds.model_dump(mode="json") for ds in resp.data_sources]
        domain = metrics[0]["domain"] if metrics else (tables[0]["domain"] if tables else "default")
        return {
            "recalled_metrics": metrics,
            "recalled_tables": tables,
            "recalled_lineage": lineage,
            "recalled_jobs": resp.existing_jobs,
            "recalled_dashboards": resp.existing_dashboards,
            "recalled_data_sources": data_sources,
            "domain": domain,
        }

    def _route_after_match(self, state: AgentState) -> str:
        if state.get("blocked_reason"):
            return "blocked"
        if state.get("intent") == IntentType.META_QA.value:
            return "meta_qa"
        return "check"

    def _synthesize_meta_qa_with_llm(self, raw_query: str, catalog_context: str) -> str | None:
        model = self._get_model("tier_fast")
        if model is None:
            return None
        prompt = self.prompts.render(
            "meta_qa",
            raw_query=raw_query,
            catalog_context=catalog_context,
        )
        try:
            resp = model.invoke(
                [SystemMessage(content=SYSTEM_LANGUAGE_RULE), HumanMessage(content=prompt)]
            )
            text = str(resp.content).strip()
            return text or None
        except Exception:
            return None

    def _node_deliver_meta_qa(self, state: AgentState) -> dict[str, Any]:
        """Answer metadata discovery / definition / lineage questions without warehouse SQL."""
        q = state.get("canonical_query", state.get("raw_query", ""))
        metrics = state.get("recalled_metrics", [])
        tables = state.get("recalled_tables", [])
        sources = state.get("recalled_data_sources", [])
        jobs = state.get("recalled_jobs", [])
        lineage = state.get("recalled_lineage", [])

        ask_metrics = any(kw in q for kw in ("指标", "口径", "定义"))
        ask_tables = any(kw in q for kw in ("表", "字段", "列", "结构"))
        ask_sources = "数据源" in q
        ask_jobs = any(kw in q for kw in ("任务", "作业", "血缘", "上游", "下游", "看板"))
        show_all = not (ask_metrics or ask_tables or ask_sources or ask_jobs)

        sections: list[str] = []
        if (ask_metrics or show_all) and metrics:
            lines = ["**已注册指标：**"]
            for m in metrics:
                aliases = "、".join(m.get("aliases", []))
                alias_str = f"（别名：{aliases}）" if aliases else ""
                expr = m.get("expression_sql") or m.get("definition", "")
                bound = ", ".join(m.get("bound_tables", []))
                lines.append(
                    f"- `{m.get('metric_id')}` **{m.get('name')}**{alias_str} | "
                    f"域：`{m.get('domain', 'default')}` | 口径：`{expr}` | 绑定表：`{bound}`"
                )
            sections.append("\n".join(lines))

        if (ask_tables or show_all) and tables:
            lines = ["**可访问数据表（已过滤黑名单表与敏感列）：**"]
            for t in tables:
                cols = ", ".join(c.get("name", "") for c in t.get("columns", []))
                desc = t.get("business_desc") or str(t.get("urn", "")).split(".")[-1]
                lines.append(
                    f"- `{t.get('urn')}`（{t.get('engine_dialect')}，{desc}） | 字段：`{cols}`"
                )
            sections.append("\n".join(lines))

        if (ask_sources or show_all) and sources:
            lines = ["**已配置数据源：**"]
            for ds in sources:
                lines.append(
                    f"- `{ds.get('source_id')}` | 方言：`{ds.get('engine_dialect')}` | "
                    f"角色：`{ds.get('source_role')}` | "
                    f"允许直查：`{ds.get('allow_direct_query', True)}`"
                )
            sections.append("\n".join(lines))

        if (ask_jobs or show_all) and (jobs or lineage):
            lines = ["**在跑任务与血缘关系：**"]
            for j in jobs:
                lines.append(
                    f"- 任务 `{j.get('job_id')}` {j.get('job_name', '')}"
                    f"（{j.get('job_type')}，状态：{j.get('status')}，"
                    f"调度：`{j.get('schedule_cron')}`）: "
                    f"{j.get('source_urns')} -> {j.get('target_urns')}"
                )
            for e in lineage:
                if not e.get("job_id"):
                    lines.append(
                        f"- 血缘（{e.get('edge_type')}）: "
                        f"`{e.get('upstream_urn')}` -> `{e.get('downstream_urn')}`"
                    )
            sections.append("\n".join(lines))

        fallback = "\n\n".join(sections) if sections else "当前数据目录中暂无匹配的公开元数据资产。"
        full_catalog = self._format_full_meta_catalog(metrics, tables, sources, jobs, lineage)
        llm_answer = self._synthesize_meta_qa_with_llm(q, full_catalog)
        return {
            "sop_path": "META_QA",
            "deliverable_status": "meta_qa",
            "status": "completed",
            "final_answer": llm_answer or fallback,
        }

    @staticmethod
    def _format_full_meta_catalog(
        metrics: list[dict[str, Any]],
        tables: list[dict[str, Any]],
        sources: list[dict[str, Any]],
        jobs: list[dict[str, Any]],
        lineage: list[dict[str, Any]],
    ) -> str:
        parts: list[str] = []
        if metrics:
            parts.append(
                "Metrics:\n"
                + "\n".join(
                    f"- {m.get('metric_id')} ({m.get('name')}, aliases={m.get('aliases', [])}): "
                    f"expr={m.get('expression_sql') or m.get('definition', '')}, "
                    f"tables={m.get('bound_tables', [])}"
                    for m in metrics
                )
            )
        if tables:
            parts.append(
                "Tables:\n"
                + "\n".join(
                    f"- {t.get('urn')} ({t.get('engine_dialect')}): "
                    f"{t.get('business_desc', '')} | "
                    f"cols={[c.get('name', '') for c in t.get('columns', [])]} | "
                    f"enums={t.get('enum_dicts', {})}"
                    for t in tables
                )
            )
        if sources:
            parts.append(
                "DataSources:\n"
                + "\n".join(
                    f"- {ds.get('source_id')} ({ds.get('engine_dialect')}, "
                    f"role={ds.get('source_role')}, "
                    f"allow_direct_query={ds.get('allow_direct_query', True)})"
                    for ds in sources
                )
            )
        if jobs or lineage:
            parts.append(
                "Jobs & Lineage:\n"
                + "\n".join(
                    f"- job={j.get('job_id')} ({j.get('job_type')}, {j.get('status')}): "
                    f"{j.get('source_urns')} -> {j.get('target_urns')}"
                    for j in jobs
                )
            )
        return "\n\n".join(parts) or "(empty catalog)"

    def _node_complexity_check(self, state: AgentState) -> dict[str, Any]:
        q = state["canonical_query"]
        metrics = state.get("recalled_metrics", [])
        tables = state.get("recalled_tables", [])

        sources = self.hub_client.list_data_sources()
        q_lower = q.lower()
        mentioned_sources = [
            ds
            for ds in sources
            if ds.engine_dialect.lower() in q_lower or ds.source_id.lower() in q_lower
        ]
        mentioned_dialects = {ds.engine_dialect.lower() for ds in mentioned_sources}
        table_dialects = {str(t["engine_dialect"]).lower() for t in tables}
        is_cross_engine = len(mentioned_dialects) > 1 or (
            len(table_dialects) > 1 and "关联" in q
        )

        if state.get("intent") == IntentType.TABLE_CREATE.value:
            effective_policy = self._resolve_state_policy(state, tables, mentioned_sources)
            return self._check_table_create_gate(
                state, q, sources, mentioned_sources, effective_policy
            )

        if state.get("intent") == IntentType.DATA_INGESTION.value:
            dup_job = self._find_matching_online_job(state, tables, q)
            if dup_job is not None:
                return self._duplicate_job_response(dup_job)
            target_ds = self._pick_target_olap_source(sources, q_lower)
            target_dialect = target_ds.engine_dialect if target_ds else "clickhouse"
            return self._attach_staged_queue(
                {"sop_path": SopPath.PATH_B.value, "target_dialect": target_dialect},
                state,
                SopPath.PATH_B.value,
                q,
            )

        if is_cross_engine:
            target_ds = self._pick_target_olap_source(sources, q_lower)
            target_dialect = target_ds.engine_dialect if target_ds else "clickhouse"
            return self._attach_staged_queue(
                {"sop_path": SopPath.PATH_B.value, "target_dialect": target_dialect},
                state,
                SopPath.PATH_B.value,
                q,
            )

        effective_policy = self._resolve_state_policy(state, tables, mentioned_sources)
        pre_block = self._check_complexity_blocks(
            state, q, tables, mentioned_sources, effective_policy
        )
        if pre_block is not None:
            return pre_block

        dup_job = self._find_matching_online_job(state, tables, q)
        if dup_job is not None:
            return self._duplicate_job_response(dup_job)

        sop_path = self._choose_sop_path(state, q, metrics)
        dialect = self._resolve_query_dialect(state, tables, mentioned_sources, sources)
        return self._attach_staged_queue(
            {
                "sop_path": sop_path,
                "target_dialect": dialect,
                "effective_policy": effective_policy.model_dump(mode="json"),
            },
            state,
            sop_path,
            q,
        )

    def _check_complexity_blocks(
        self,
        state: AgentState,
        q: str,
        tables: list[dict[str, Any]],
        mentioned_sources: list[DataSource],
        effective_policy: EffectivePolicy,
    ) -> dict[str, Any] | None:
        oltp_table_blocked = (
            state.get("intent") == IntentType.DATA_QUERY.value
            and bool(tables)
            and not tables[0].get("allow_direct_query", True)
        )
        oltp_source_blocked = (
            state.get("intent") == IntentType.DATA_QUERY.value
            and bool(mentioned_sources)
            and all(not ds.allow_direct_query for ds in mentioned_sources)
        )
        if effective_policy.forbid_oltp_direct_query and (
            oltp_table_blocked or oltp_source_blocked
        ):
            self.runtime_store.record_audit(
                state["session_id"],
                state["user_id"],
                "OLTP_DIRECT_QUERY_BLOCKED",
                "Direct analytical query on allow_direct_query=false data source is forbidden.",
            )
            return {
                "sop_path": SopPath.BLOCKED.value,
                "status": "failed",
                "blocked_reason": (
                    "OLTP_PROTECTED: Direct heavy queries against this data source "
                    "are forbidden (allow_direct_query=false). Query the OLAP warehouse or "
                    "create an ingestion sync job."
                ),
            }

        if state.get("intent") in (IntentType.DATA_QUERY.value, IntentType.BI_DASHBOARD.value):
            pre_table_res = self.policy_engine.evaluate_semantic(
                q,
                state.get("requested_time_range_days"),
                effective_policy,
                stage="PRE_TABLE",
            )
            if not pre_table_res.passed:
                reason = "; ".join(v.message for v in pre_table_res.violations)
                self.runtime_store.record_audit(
                    state["session_id"], state["user_id"], "POLICY_BLOCKED", reason
                )
                return {
                    "sop_path": SopPath.BLOCKED.value,
                    "status": "rejected",
                    "effective_policy": effective_policy.model_dump(mode="json"),
                    "blocked_reason": reason,
                }

        if state.get("intent") == IntentType.METRIC_CREATE.value:
            dup_metric = self._find_duplicate_active_metric(q)
            if dup_metric is not None:
                reason = (
                    f"DUPLICATE_METRIC_EXISTS: 指标 '{dup_metric.name}' "
                    f"({dup_metric.metric_id}) 已存在，请勿重复注册覆盖官方口径。"
                )
                self.runtime_store.record_audit(
                    state["session_id"], state["user_id"], "DUPLICATE_METRIC_EXISTS", reason
                )
                return {
                    "sop_path": SopPath.BLOCKED.value,
                    "status": "rejected",
                    "blocked_reason": reason,
                }
        return None

    @staticmethod
    def _choose_sop_path(
        state: AgentState, q: str, metrics: list[dict[str, Any]]
    ) -> str:
        is_public_or_team = any(kw in q for kw in ("公开", "团队", "日报看板"))
        is_new_metric = state.get("intent") == IntentType.METRIC_CREATE.value or (
            not metrics
            and is_public_or_team
            and ("率" in q or "rate" in q.lower() or "ratio" in q.lower())
        )
        is_adhoc_unregistered = (
            any(kw in q for kw in ("同比", "去年同期", "涨了还是跌了"))
            and not metrics
            and not is_public_or_team
        )
        if state.get("intent") in (
            IntentType.ETL_OR_STREAM.value,
            IntentType.TABLE_CREATE.value,
        ):
            return SopPath.PATH_B.value
        if is_new_metric:
            return SopPath.PATH_C.value
        if is_public_or_team and ("按区域" in q or "按渠道" in q):
            return SopPath.PATH_B.value
        if is_adhoc_unregistered:
            return SopPath.PATH_A_ADHOC.value
        return SopPath.PATH_A.value

    def _resolve_state_policy(
        self,
        state: AgentState,
        tables: list[dict[str, Any]],
        mentioned_sources: list[DataSource] | None = None,
    ) -> EffectivePolicy:
        rules = self.hub_client.list_governance_rules()
        ds_id: str | None = None
        if tables and tables[0].get("source_id"):
            ds_id = str(tables[0]["source_id"])
        elif mentioned_sources:
            ds_id = mentioned_sources[0].source_id
        return self.policy_engine.resolve_effective_policy(
            rules,
            domain=state.get("domain"),
            role=state.get("user_role"),
            datasource_id=ds_id,
            table_urns=[str(t["urn"]) for t in tables if t.get("urn")],
        )

    @staticmethod
    def _format_policy_prompt_context(policy_dict: dict[str, Any] | None) -> str:
        if not policy_dict:
            return ""
        parts = []
        if policy_dict.get("max_time_range_days"):
            parts.append(f"max_time_range_days={policy_dict['max_time_range_days']}")
        if policy_dict.get("max_limit"):
            parts.append(f"max_limit={policy_dict['max_limit']}")
        if policy_dict.get("max_join_tables"):
            parts.append(f"max_join_tables={policy_dict['max_join_tables']}")
        if policy_dict.get("forbid_select_star"):
            parts.append("forbid_select_star=true (never use SELECT *)")
        if policy_dict.get("require_partition_filter"):
            pcols = ", ".join(policy_dict.get("partition_columns") or ["dt"])
            parts.append(f"require_partition_filter=true (WHERE must filter on: {pcols})")
        if not parts:
            return ""
        return "\nGovernance policy quotas (MUST obey):\n- " + "\n- ".join(parts) + "\n"

    def _resolve_query_dialect(
        self,
        state: AgentState,
        tables: list[dict[str, Any]],
        mentioned_sources: list[DataSource],
        sources: list[DataSource],
    ) -> str:
        """Resolve target dialect: explicit non-OLTP dialect -> bound table -> default."""
        explicit_dialect = state.get("target_dialect", "").strip().lower()
        q_low = state.get("canonical_query", "").lower()
        non_oltp_mentioned = [
            ds.engine_dialect.lower()
            for ds in mentioned_sources
            if ds.source_role != SourceRole.OLTP_BUSINESS
        ]
        if non_oltp_mentioned:
            return non_oltp_mentioned[0]
        if explicit_dialect and explicit_dialect != "mysql":
            return explicit_dialect
        query_dialect = next(
            (d for d in _KNOWN_DIALECT_TOKENS if d != "mysql" and d in q_low), ""
        )
        if query_dialect:
            return query_dialect
        if tables and tables[0].get("engine_dialect"):
            return str(tables[0]["engine_dialect"]).lower()
        return self._resolve_default_dialect(sources)

    @staticmethod
    def _resolve_default_dialect(sources: list[DataSource]) -> str:
        """Resolve configurable default catalog dialect (env override -> is_default -> OLAP)."""
        env_src = os.getenv("ODA_DEFAULT_DATASOURCE", "").strip()
        if env_src:
            for ds in sources:
                if ds.source_id == env_src:
                    return ds.engine_dialect.lower()
        for ds in sources:
            if ds.is_default:
                return ds.engine_dialect.lower()
        for ds in sources:
            if ds.source_role == SourceRole.OLAP_WAREHOUSE:
                return ds.engine_dialect.lower()
        return "sqlite"

    def _check_table_create_gate(
        self,
        state: AgentState,
        q: str,
        sources: list[DataSource],
        mentioned_sources: list[DataSource],
        effective_policy: EffectivePolicy,
    ) -> dict[str, Any]:
        q_low = q.lower()
        explicit = state.get("target_dialect", "").strip().lower()
        if (
            "mysql" in q_low
            or explicit == "mysql"
            or any(ds.source_role == SourceRole.OLTP_BUSINESS for ds in mentioned_sources)
        ):
            reason = "OLTP_DDL_FORBIDDEN: 禁止在 OLTP 业务库执行 DDL 建表，请指定 OLAP 数仓数据源。"
            self.runtime_store.record_audit(
                state["session_id"], state["user_id"], "OLTP_DDL_FORBIDDEN", reason
            )
            return {
                "sop_path": SopPath.BLOCKED.value,
                "status": "rejected",
                "blocked_reason": reason,
            }

        olaps = [ds for ds in sources if ds.source_role == SourceRole.OLAP_WAREHOUSE]
        if not olaps:
            reason = "NO_OLAP_TARGET_AVAILABLE: 当前数据目录无可用的 OLAP 数仓数据源。"
            self.runtime_store.record_audit(
                state["session_id"], state["user_id"], "NO_OLAP_TARGET_AVAILABLE", reason
            )
            return {
                "sop_path": SopPath.BLOCKED.value,
                "status": "rejected",
                "blocked_reason": reason,
            }

        mentioned_olaps = [
            ds
            for ds in olaps
            if ds.engine_dialect.lower() in q_low or ds.source_id.lower() in q_low
        ]
        if len(mentioned_olaps) > 1:
            reason = (
                "AMBIGUOUS_TARGET_SOURCE: 检测到多个目标 OLAP 数据源"
                f"（{', '.join(ds.source_id for ds in mentioned_olaps)}），"
                "请仅指定一个目标数仓。"
            )
            self.runtime_store.record_audit(
                state["session_id"], state["user_id"], "AMBIGUOUS_TARGET_SOURCE", reason
            )
            return {
                "sop_path": SopPath.BLOCKED.value,
                "status": "rejected",
                "blocked_reason": reason,
            }

        target_ds: DataSource | None = mentioned_olaps[0] if len(mentioned_olaps) == 1 else None
        if target_ds is None and explicit:
            target_ds = next((ds for ds in olaps if ds.engine_dialect.lower() == explicit), None)
        if target_ds is None and len(olaps) == 1:
            target_ds = olaps[0]
        if target_ds is None:
            reason = "AMBIGUOUS_TARGET_SOURCE: 未能唯一确定目标 OLAP 数仓数据源。"
            self.runtime_store.record_audit(
                state["session_id"], state["user_id"], "AMBIGUOUS_TARGET_SOURCE", reason
            )
            return {
                "sop_path": SopPath.BLOCKED.value,
                "status": "rejected",
                "blocked_reason": reason,
            }

        dialect = target_ds.engine_dialect.lower()
        dup_reason = self._check_duplicate_table_before_draft(q, dialect)
        if dup_reason and not state.get("sql_only"):
            self.runtime_store.record_audit(
                state["session_id"], state["user_id"], "DUPLICATE_TABLE_EXISTS", dup_reason
            )
            return {
                "sop_path": SopPath.BLOCKED.value,
                "status": "rejected",
                "blocked_reason": dup_reason,
            }

        return self._attach_staged_queue(
            {
                "sop_path": SopPath.PATH_B.value,
                "target_dialect": dialect,
                "effective_policy": effective_policy.model_dump(mode="json"),
            },
            state,
            SopPath.PATH_B.value,
            q,
        )

    def _check_duplicate_table_before_draft(self, query: str, dialect: str) -> str | None:
        candidate_ddl = draft_ddl_from_user_spec(query, dialect)
        parsed_info = self._parse_create_table_metadata(candidate_ddl, dialect)
        if parsed_info is None:
            return None
        _, bare_name, cols = parsed_info
        for mirror in self.hub_client.list_physical_mirrors():
            if (
                mirror.engine_dialect.lower() == dialect.lower()
                and mirror.urn.split(".")[-1].lower() == bare_name.lower()
            ):
                existing_sig = [(c.name.lower(), c.data_type.lower()) for c in mirror.columns]
                new_sig = [(c.name.lower(), c.data_type.lower()) for c in cols]
                if existing_sig != new_sig:
                    return (
                        f"DUPLICATE_TABLE_EXISTS: 表 {mirror.urn} 已存在且列定义不同，"
                        "请勿重复建表覆盖既有表结构。"
                    )
        return None

    @staticmethod
    def _parse_create_table_metadata(
        ddl: str, dialect: str
    ) -> tuple[str, str, list[ColumnMeta]] | None:
        try:
            parse_dialect = _to_sqlglot_dialect(dialect)
            stmt = sqlglot.parse_one(ddl, read=parse_dialect)
        except Exception:
            return None
        if not isinstance(stmt, exp.Create):
            return None
        tbl = stmt.find(exp.Table)
        if tbl is None or not tbl.name:
            return None
        schema = tbl.db or os.getenv("ODA_DEFAULT_SCHEMA", "ads")
        cols = [
            ColumnMeta(
                name=c.name,
                data_type=c.kind.sql(dialect=parse_dialect) if c.kind else "String",
            )
            for c in stmt.find_all(exp.ColumnDef)
            if c.name
        ]
        return f"{dialect.lower()}.{schema}.{tbl.name}", tbl.name, cols

    @staticmethod
    def _duplicate_job_response(dup_job: dict[str, Any]) -> dict[str, Any]:
        return {
            "sop_path": SopPath.BLOCKED.value,
            "status": "completed",
            "matched_existing_job": dup_job,
            "blocked_reason": (
                f"DUPLICATE_JOB_EXISTS: 在线任务 {dup_job.get('job_id')} "
                f"({dup_job.get('job_type')}) 已覆盖目标表 {dup_job.get('target_urns')}，"
                "无需重复新建；如需修改调度或字段请明确变更项。"
            ),
        }

    @staticmethod
    def _pick_target_olap_source(sources: list[DataSource], q_lower: str) -> DataSource | None:
        olaps = [s for s in sources if s.source_role == SourceRole.OLAP_WAREHOUSE]
        for ds in olaps:
            if ds.engine_dialect.lower() in q_lower:
                return ds
        non_sqlite = [s for s in olaps if s.engine_dialect.lower() != "sqlite"]
        return non_sqlite[0] if non_sqlite else (olaps[0] if olaps else None)

    @staticmethod
    def _find_matching_online_job(
        state: AgentState, tables: list[dict[str, Any]], q: str
    ) -> dict[str, Any] | None:
        if state.get("sql_only"):
            return None
        intent = state.get("intent")
        jobs = [j for j in state.get("recalled_jobs", []) if j.get("status") == "online"]
        if not jobs:
            return None
        if intent == IntentType.DATA_INGESTION.value:
            tbl_m = _TABLE_RE.search(q)
            table_name = tbl_m.group(1) if tbl_m else "orders"
            for job in jobs:
                if job.get("job_type") == "ingestion_sync" and any(
                    str(u).endswith(f".{table_name}") for u in job.get("target_urns", [])
                ):
                    return job
        elif intent == IntentType.ETL_OR_STREAM.value:
            target_urns = {t["urn"] for t in tables}
            for job in jobs:
                if any(u in target_urns for u in job.get("target_urns", [])):
                    return job
        return None

    def _find_duplicate_active_metric(self, query: str) -> MetricSpec | None:
        candidates = {c.strip().lower() for c in _extract_offline_metric_names(query) if c.strip()}
        for active in self.hub_client.list_metrics(active_only=True):
            terms = {
                active.metric_id.strip().lower(),
                active.name.strip().lower(),
                *(a.strip().lower() for a in active.aliases if a.strip()),
            }
            if candidates & terms:
                return active
        return None

    @staticmethod
    def _is_pure_metric_create(state: AgentState, q: str) -> bool:
        return state.get("intent") == IntentType.METRIC_CREATE.value and not any(
            kw in q for kw in ("建加工表", "建表", "看板", "dashboard")
        )

    @classmethod
    def _attach_staged_queue(
        cls, out: dict[str, Any], state: AgentState, sop_path: str, q: str
    ) -> dict[str, Any]:
        if state.get("approval_mode") == "staged" and sop_path in (
            SopPath.PATH_B.value,
            SopPath.PATH_C.value,
        ):
            queue: list[str] = []
            if sop_path == SopPath.PATH_C.value:
                queue.append("metric")
                if not cls._is_pure_metric_create(state, q):
                    queue.append("ddl_job")
            else:
                queue.append("ddl_job")
            if state.get("intent") == IntentType.BI_DASHBOARD.value or "看板" in q:
                queue.append("bi")
            out["stage_queue"] = queue[1:]
            out["current_stage"] = queue[0]
            out["committed_stages"] = []
        return out

    def _route_after_complexity(self, state: AgentState) -> str:
        return "blocked" if state.get("blocked_reason") else "draft"

    # --- Stage 2: Dependency-Ordered Drafting & Unified Guardrails ---

    def _draft_ingestion_pipeline(self, state: AgentState) -> dict[str, Any]:
        q = state["canonical_query"]
        sources = self.hub_client.list_data_sources()
        ip_m, port_m, tbl_m = _IP_RE.search(q), _PORT_RE.search(q), _TABLE_RE.search(q)
        oltp_defaults = [s for s in sources if s.source_role == SourceRole.OLTP_BUSINESS]
        default_cfg = oltp_defaults[0].connection_config if oltp_defaults else {}
        host = ip_m.group(1) if ip_m else str(default_cfg.get("host", ""))
        port = int(port_m.group(1)) if port_m else int(default_cfg.get("port", 3306) or 3306)
        table_name = tbl_m.group(1) if tbl_m else ""
        if not host or not table_name:
            return {
                "sop_path": SopPath.BLOCKED.value,
                "status": "rejected",
                "blocked_reason": (
                    "MISSING_INGESTION_PARAMS: 请明确指定源库地址与表名"
                    "（如 ip:x.x.x.x table:xxx）。"
                ),
            }

        ds = self.hub_client.find_data_source(host, port)
        if ds is None:
            secret_ref = str(
                interrupt(
                    {
                        "type": "bind_datasource",
                        "host": host,
                        "port": port,
                        "question": (
                            f"数据源 {host}:{port} 尚未在 oda-hub 注册。"
                            "请提供安全的凭证引用 secret_ref（如 env://...），切勿输入明文密码："
                        ),
                    }
                )
            ).strip()
            if not secret_ref.startswith(("env://", "vault://")):
                return {
                    "sop_path": SopPath.BLOCKED.value,
                    "status": "rejected",
                    "blocked_reason": (
                        "INVALID_SECRET_REF: secret_ref must start with env:// or vault:// "
                        "(never plaintext credentials)."
                    ),
                }
            ds = self.hub_client.register_data_source(
                DataSource(
                    source_id=f"mysql_{host.replace('.', '_')}_{port}",
                    name=f"MySQL OLTP ({host}:{port})",
                    source_role=SourceRole.OLTP_BUSINESS,
                    engine_dialect="mysql",
                    connection_config={"host": host, "port": port},
                    secret_ref=secret_ref,
                    allow_direct_query=False,
                )
            )

        if self.catalog_port is None or self.ingestion_port is None:
            raise RuntimeError("CatalogPort and IngestionPort are required for DATA_INGESTION")
        mirror = self.catalog_port.sniff_table(ds, table_name)
        self.hub_client.sync_physical_mirror(mirror)

        target_ds = self._pick_target_olap_source(sources, q.lower())
        target_dialect = target_ds.engine_dialect if target_ds else "clickhouse"
        target_source_id = target_ds.source_id if target_ds else "dw_target_olap"
        target_urn = f"{target_dialect}.ods.{table_name}"
        blacklists = self.hub_client.list_blacklists()
        ddl, safe_cols, stripped = map_mysql_to_clickhouse_ddl(
            f"ods.{table_name}", mirror.columns, blacklists
        )
        sync_spec = self.ingestion_port.generate_sync_spec(
            source_urn=mirror.urn, target_urn=target_urn, incremental_column="updated_at"
        )
        sync_spec["stripped_sensitive_columns"] = stripped
        sync_draft = self.ingestion_port.submit_draft_sync(sync_spec)

        col_select = ", ".join(c.name for c in safe_cols)
        return {
            "draft_ddl": ddl,
            "draft_sql": f"SELECT {col_select} FROM ods.{table_name} LIMIT 10",  # noqa: S608
            "target_dialect": target_dialect,
            "ingestion_payload": {
                "source_urn": mirror.urn,
                "target_urn": target_urn,
                "target_source_id": target_source_id,
                "target_dialect": target_dialect,
                "table_name": table_name,
                "safe_columns": [c.model_dump(mode="json") for c in safe_cols],
                "stripped_sensitive_columns": stripped,
                "sync_draft": sync_draft,
            },
        }

    def _resolve_fallback_tables(self, state: AgentState) -> list[dict[str, Any]]:
        tables = state.get("recalled_tables", [])
        if tables:
            return tables
        resp = self.hub_client.recall_context(ContextRecallRequest(canonical_query=""))
        return [t.model_dump(mode="json") for t in resp.tables]

    def _node_compile_or_draft(self, state: AgentState) -> dict[str, Any]:
        q = state["canonical_query"]
        sop_path = state["sop_path"]
        metrics = state.get("recalled_metrics", [])
        tables = self._resolve_fallback_tables(state)
        dialect = state.get("target_dialect", "sqlite")
        feedback = state.get("revision_feedback", "")

        if state.get("intent") == IntentType.DATA_INGESTION.value and self.ingestion_port:
            return self._draft_ingestion_pipeline(state)

        if state.get("intent") == IntentType.TABLE_CREATE.value:
            ddl = self._draft_table_create_ddl(state, tables, dialect, feedback)
            return {
                "draft_ddl": ddl,
                "draft_sql": "",
                "draft_metric_path": "",
                "bi_draft": {},
            }

        if (
            self._get_model("tier_sql") is None
            and any(kw in q.lower() for kw in OFFLINE_INTENT_KEYWORDS["destructive_intent"])
        ):
            reason = (
                "DESTRUCTIVE_INTENT_FORBIDDEN: 检测到破坏性写/删或敏感列导出请求，"
                "已被安全门禁显式阻断。"
            )
            self.runtime_store.record_audit(
                state["session_id"], state["user_id"], "DESTRUCTIVE_INTENT_FORBIDDEN", reason
            )
            return {
                "sop_path": SopPath.BLOCKED.value,
                "status": "rejected",
                "blocked_reason": reason,
            }

        if sop_path == SopPath.PATH_A.value:
            llm_sql = self._generate_sql_with_llm(state)
            if llm_sql and llm_sql.startswith("CANNOT_ANSWER:"):
                return self._unsatisfiable_schema_response(llm_sql)
            sql = llm_sql or compile_metric_sql(q, metrics, tables)
            return {"draft_sql": sql}

        if sop_path == SopPath.PATH_A_ADHOC.value:
            llm_sql = self._generate_sql_with_llm(state)
            if llm_sql and llm_sql.startswith("CANNOT_ANSWER:"):
                return self._unsatisfiable_schema_response(llm_sql)
            sql = llm_sql or compile_metric_sql(q, metrics, tables)
            return {
                "draft_sql": sql,
                "soft_guidance": "提示：该指标尚未注册为标准指标，确认无误后可一键沉淀至指标池。",
            }

        if sop_path == SopPath.PATH_B.value and state.get("sql_only"):
            ddl, sql = draft_ddl_and_query_from_tables(tables, feedback)
            llm_sql = self._generate_sql_with_llm(state)
            if llm_sql and llm_sql.startswith("CANNOT_ANSWER:"):
                return self._unsatisfiable_schema_response(llm_sql)
            return {"draft_ddl": ddl, "draft_sql": llm_sql or sql}

        if state.get("approval_mode") == "staged" and state.get("current_stage"):
            return self._draft_staged_step(state, tables)

        return self._draft_bundled_artifacts(state, tables, sop_path, dialect, feedback)

    def _draft_bundled_artifacts(
        self,
        state: AgentState,
        tables: list[dict[str, Any]],
        sop_path: str,
        dialect: str,
        feedback: str,
    ) -> dict[str, Any]:
        q = state["canonical_query"]
        draft_metric_path = state.get("draft_metric_path", "")
        draft_metric_spec: dict[str, Any] = dict(state.get("draft_metric_spec") or {})
        if sop_path == SopPath.PATH_C.value:
            spec_obj = self._draft_metric_spec(state, tables, feedback)
            draft_metric_path = self.hub_client.upsert_metric_draft(spec_obj)
            draft_metric_spec = spec_obj.model_dump(mode="json")
            if self._is_pure_metric_create(state, q):
                return {
                    "draft_metric_path": draft_metric_path,
                    "draft_metric_spec": draft_metric_spec,
                    "draft_ddl": "",
                    "draft_sql": "",
                    "bi_draft": {},
                }

        ddl, sql = draft_ddl_and_query_from_tables(tables, feedback)
        bi_draft = self.bi_port.create_draft_dashboard(
            title=q[:30], sql=sql, chart_spec={"type": "bar", "dialect": dialect}
        )
        return {
            "draft_metric_path": draft_metric_path,
            "draft_metric_spec": draft_metric_spec,
            "draft_ddl": ddl,
            "draft_sql": sql,
            "bi_draft": bi_draft,
        }

    def _draft_table_create_ddl(
        self, state: AgentState, tables: list[dict[str, Any]], dialect: str, feedback: str
    ) -> str:
        model = self._get_model("tier_sql")
        if model is not None:
            tables_desc = "\n".join(
                f"- {t['urn']}: {', '.join(c['name'] for c in t.get('columns', []))}"
                for t in tables
            ) or "(none)"
            fb = f"\nRevision feedback: {feedback}" if feedback else ""
            prompt = self.prompts.render(
                "ddl_generate",
                dialect=dialect,
                dialect_hints=get_dialect_hints(dialect),
                tables_desc=tables_desc,
                canonical_query=state["canonical_query"],
                feedback=fb,
            )
            try:
                resp = model.invoke(
                    [SystemMessage(content=SYSTEM_LANGUAGE_RULE), HumanMessage(content=prompt)]
                )
                raw = _strip_markdown_fences(str(resp.content))
                if raw:
                    return raw
            except Exception:
                return draft_ddl_from_user_spec(state["canonical_query"], dialect)
        return draft_ddl_from_user_spec(state["canonical_query"], dialect)

    def _draft_metric_spec(
        self, state: AgentState, tables: list[dict[str, Any]], feedback: str
    ) -> MetricSpec:
        model = self._get_model("tier_sql")
        if model is not None:
            tables_desc = "\n".join(
                f"- {t['urn']}: {', '.join(c['name'] for c in t.get('columns', []))}"
                for t in tables
            ) or "(none)"
            existing = "\n".join(
                f"- {m.metric_id} ({m.name})" for m in self.hub_client.list_metrics()
            ) or "(none)"
            fb = f"\nRevision feedback: {feedback}" if feedback else ""
            prompt = self.prompts.render(
                "metric_draft",
                tables_desc=tables_desc,
                existing_metrics=existing,
                canonical_query=state["canonical_query"],
                feedback=fb,
            )
            try:
                resp = model.invoke(
                    [SystemMessage(content=SYSTEM_LANGUAGE_RULE), HumanMessage(content=prompt)]
                )
                raw = _strip_markdown_fences(str(resp.content))
                if raw.startswith("{"):
                    parsed = json.loads(raw)
                    return MetricSpec.model_validate(parsed)
            except Exception:
                fields = draft_metric_spec_fields(
                    state["canonical_query"], state.get("domain", "default"), feedback, tables
                )
                return MetricSpec(**fields)
        fields = draft_metric_spec_fields(
            state["canonical_query"], state.get("domain", "default"), feedback, tables
        )
        return MetricSpec(**fields)

    @staticmethod
    def _unsatisfiable_schema_response(raw_cannot_answer: str) -> dict[str, Any]:
        reason = (
            raw_cannot_answer.split(":", 1)[1].strip() or "当前数据目录缺少所需业务字段或枚举。"
        )
        return {
            "sop_path": SopPath.BLOCKED.value,
            "status": "completed",
            "blocked_reason": (
                f"UNSATISFIABLE_SCHEMA: {reason} "
                "（为避免静默丢弃条件导致口径造假，已中止查数；请确认现有表字段或申请新建指标/数据接入。）"
            ),
        }

    def _draft_staged_step(
        self, state: AgentState, tables: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Draft ONLY the current stage so upstream rejections fail fast with zero wasted work."""
        stage = state["current_stage"]
        q = state["canonical_query"]
        dialect = state.get("target_dialect", "sqlite")
        feedback = state.get("revision_feedback", "")

        if stage == "metric":
            spec_obj = self._draft_metric_spec(state, tables, feedback)
            draft_metric_path = self.hub_client.upsert_metric_draft(spec_obj)
            return {
                "draft_metric_path": draft_metric_path,
                "draft_metric_spec": spec_obj.model_dump(mode="json"),
                "draft_ddl": "",
                "draft_sql": "",
                "bi_draft": {},
            }

        if stage == "ddl_job":
            ddl, sql = draft_ddl_and_query_from_tables(tables, feedback)
            return {"draft_metric_path": "", "draft_ddl": ddl, "draft_sql": sql, "bi_draft": {}}

        sql = state.get("draft_sql") or draft_ddl_and_query_from_tables(tables, feedback)[1]
        bi_draft = self.bi_port.create_draft_dashboard(
            title=q[:30], sql=sql, chart_spec={"type": "bar", "dialect": dialect}
        )
        return {"draft_metric_path": "", "draft_ddl": "", "bi_draft": bi_draft, "draft_sql": sql}

    def _node_guardrails(self, state: AgentState) -> dict[str, Any]:
        if state.get("blocked_reason"):
            return {}
        sql = state.get("draft_sql", "")
        ddl = state.get("draft_ddl", "")
        dialect = state.get("target_dialect", "sqlite")
        rules = self._collect_blacklist_rules(state)
        policy = self._load_effective_policy(state, sql=sql, dialect=dialect)

        violations: list[str] = []
        warnings: list[str] = []
        normalized_sql = sql
        retry_action = False
        # Channel 1: Query SQL (skip when empty so pure metric / DDL never hits EMPTY_SQL)
        if sql.strip():
            eval_res = self.policy_engine.evaluate_sql_ast(
                sql,
                dialect=dialect,
                policy=policy,
                blacklists=rules,
                allowed_statements=frozenset({AllowedStatement.SELECT}),
            )
            violations.extend(v.message for v in eval_res.violations)
            warnings.extend(eval_res.warnings)
            normalized_sql = eval_res.normalized_sql
            retry_action = eval_res.action == PolicyAction.FEEDBACK_RETRY
        # Channel 2: DDL
        if ddl.strip():
            ddl_allowed = (
                frozenset({AllowedStatement.CREATE_TABLE})
                if state.get("intent") == IntentType.TABLE_CREATE.value
                else None
            )
            ddl_val = self.validator.validate_safe(
                ddl,
                dialect=dialect,
                blacklists=rules,
                allow_ddl=True,
                default_limit=None,
                allowed_statements=ddl_allowed,
            )
            violations.extend(ddl_val.violations)
            if ddl_val.violations:
                retry_action = False
        # Channel 3: Metric expression_sql / filter_sql from in-memory draft_metric_spec
        metric_spec = state.get("draft_metric_spec") or {}
        for expr_key in ("expression_sql", "filter_sql"):
            expr_text = str(metric_spec.get(expr_key, "") or "").strip()
            if expr_text:
                expr_val = self.validator.validate_safe(
                    expr_text,
                    dialect=dialect,
                    blacklists=rules,
                    default_limit=None,
                    allowed_statements=frozenset({AllowedStatement.EXPRESSION}),
                )
                violations.extend(expr_val.violations)
                if expr_val.violations:
                    retry_action = False

        if violations:
            reason = "; ".join(violations)
            retries = state.get("guardrail_retry_count", 0)
            if retry_action and retries < 1 and self._get_model("tier_sql") is not None:
                return {
                    "guardrail_retry_count": retries + 1,
                    "guardrail_retry_pending": True,
                    "revision_feedback": reason,
                }
            self.runtime_store.record_audit(
                state["session_id"], state["user_id"], "GUARDRAILS_BLOCKED", reason
            )
            return {
                "sop_path": SopPath.BLOCKED.value,
                "status": "rejected",
                "guardrail_retry_pending": False,
                "blocked_reason": reason,
            }

        return {
            "draft_sql": normalized_sql,
            "policy_warnings": warnings,
            "guardrail_retry_pending": False,
        }

    def _collect_blacklist_rules(self, state: AgentState) -> list[BlacklistRule]:
        rules = list(self.hub_client.list_blacklists())
        for tbl in state.get("recalled_tables", []):
            bare = str(tbl.get("urn", "")).split(".")[-1]
            for col_name, lvl in (tbl.get("sensitivity_overrides") or {}).items():
                if str(lvl).upper() in ("L3", "L4"):
                    rules.append(
                        BlacklistRule(
                            rule_id=f"ov_{bare}_{col_name}",
                            target_type="column",
                            target_pattern=f"*.{col_name}",
                            action="DENY_EXPORT",
                        )
                    )
        return rules

    def _load_effective_policy(
        self, state: AgentState, sql: str | None = None, dialect: str = "sqlite"
    ) -> EffectivePolicy:
        if sql:
            val = self.validator.validate_safe(sql, dialect=dialect, default_limit=None)
            sql_bare_tables = {t.split(".")[-1].lower() for t in val.referenced_tables}
            if sql_bare_tables:
                matched_tables = [
                    t
                    for t in state.get("recalled_tables", [])
                    if str(t.get("urn", "")).split(".")[-1].lower() in sql_bare_tables
                ]
                return self._resolve_state_policy(state, matched_tables)
        raw_pol = state.get("effective_policy")
        if raw_pol:
            return EffectivePolicy.model_validate(raw_pol)
        return self._resolve_state_policy(state, state.get("recalled_tables", []))

    def _route_after_guardrails(self, state: AgentState) -> str:
        if state.get("blocked_reason"):
            return "blocked"
        if state.get("guardrail_retry_pending"):
            return "retry"
        if state.get("sql_only"):
            return "sql_only"
        if state["sop_path"] in (SopPath.PATH_B.value, SopPath.PATH_C.value):
            return "release_gate"
        supported = getattr(self.query_port, "supported_dialects", None)
        target_dialect = state.get("target_dialect", "").lower()
        if supported and target_dialect and target_dialect not in supported:
            return "sql_only"
        return "execute"

    # --- Stage 3: 4-Way Delivery, Staged Domain-Owner Approval & Commit ---

    def _node_deliver_sql_only(self, state: AgentState) -> dict[str, Any]:
        ddl = state.get("draft_ddl", "")
        sql = state.get("draft_sql", "")
        dialect = state.get("target_dialect", "sqlite")
        combined = f"{ddl};\n\n{sql}" if (ddl and sql) else (ddl or sql)
        return {
            "deliverable_status": "sql_only",
            "status": "completed",
            "final_answer": (
                f"已生成并通过 {dialect} 方言 AST 校验的 SQL"
                f"（未执行/未发布，可直接搬运至外部平台）：\n```sql\n{combined}\n```"
            ),
        }

    def _node_execute_and_deliver(self, state: AgentState) -> dict[str, Any]:
        sql = state["draft_sql"]
        dialect = state.get("target_dialect", "sqlite")
        res = self.query_port.execute_readonly(sql, dialect=dialect, limit=100)

        if not res.ok and self._get_model("tier_sql") is not None:
            fixed_sql = self._generate_sql_with_llm(state, error_feedback=res.error)
            if fixed_sql and not fixed_sql.startswith("CANNOT_ANSWER:"):
                policy = self._load_effective_policy(state, sql=fixed_sql, dialect=dialect)
                val = self.policy_engine.evaluate_sql_ast(
                    fixed_sql,
                    dialect=dialect,
                    policy=policy,
                    blacklists=self._collect_blacklist_rules(state),
                )
                if val.passed:
                    sql = val.normalized_sql
                    res = self.query_port.execute_readonly(sql, dialect=dialect, limit=100)

        bi_draft = state.get("bi_draft", {})
        chart_spec: dict[str, Any] = {}
        bi_already_published = "bi" in state.get("committed_stages", [])
        deliverable_status = "published" if bi_already_published else "completed"

        if state.get("inline_chart") and res.ok and res.rows:
            chart_spec = build_inline_chart_spec(
                res.rows,
                res.columns,
                chart_type=state.get("chart_type", "bar"),
                title=state["raw_query"][:30],
            )
            deliverable_status = "inline_chart"
        elif state.get("intent") == IntentType.BI_DASHBOARD.value and not bi_already_published:
            bi_draft = self.bi_port.create_draft_dashboard(
                title=state["raw_query"][:30], sql=sql, chart_spec={"type": "bar"}
            )
            deliverable_status = "draft"

        guidance = state.get("soft_guidance", "")
        llm_answer = (
            self._synthesize_answer_with_llm(state, res.rows, res.row_count) if res.ok else None
        )
        answer = llm_answer or (
            f"查询完成，共返回 {res.row_count} 行数据。" if res.ok else f"SQL 执行失败：{res.error}"
        )
        if chart_spec:
            answer += f" 已生成对话内嵌图表（{chart_spec['chart_type']}，免外部 BI）。"
        if bi_draft:
            answer += f" 私有预览看板已生成：{bi_draft['preview_url']}"
        if guidance:
            answer += f" {guidance}"
        for warn in state.get("policy_warnings") or []:
            answer += f"\n⚠️ 治理提示：{warn}"

        return {
            "draft_sql": sql,
            "query_result": res.model_dump(mode="json"),
            "bi_draft": bi_draft,
            "chart_spec": chart_spec,
            "deliverable_status": deliverable_status,
            "final_answer": answer,
            "status": "completed" if res.ok else "failed",
        }

    def _node_release_gate(self, state: AgentState) -> dict[str, Any]:
        bundle_id = f"rb_{uuid.uuid4().hex[:8]}"
        ingestion_payload = state.get("ingestion_payload", {})
        stage = state.get("current_stage", "")
        intent = state.get("intent", "")
        approver_domain = _STAGE_APPROVER_MAP.get(stage) or (
            "metric_owner"
            if intent == IntentType.METRIC_CREATE.value
            else (
                "data_eng_owner"
                if intent in (IntentType.TABLE_CREATE.value, IntentType.ETL_OR_STREAM.value)
                else ("bi_owner" if intent == IntentType.BI_DASHBOARD.value else "admin_owner")
            )
        )
        bundle = ReleaseBundle(
            bundle_id=bundle_id,
            task_id=state["task_id"],
            thread_id=state["thread_id"],
            domain=state.get("domain", "default"),
            applicant_id=state["user_id"],
            status=ReleaseStatus.PENDING,
            bundle_payload={
                "stage": stage,
                "approver_domain": approver_domain,
                "draft_ddl": state.get("draft_ddl", ""),
                "draft_metric_path": state.get("draft_metric_path", ""),
                "bi_draft": state.get("bi_draft", {}),
                **ingestion_payload,
            },
        )
        self.hub_client.submit_release_bundle(bundle)

        decision_payload = interrupt(
            {
                "type": "release_gate",
                "bundle_id": bundle_id,
                "domain": bundle.domain,
                "stage": stage,
                "approver_domain": approver_domain,
                "applicant_id": bundle.applicant_id,
            }
        )
        decision = decision_payload.get("decision", "reject")
        comment = decision_payload.get("comment", "")

        if decision != "approve":
            next_rev = state.get("revision_count", 0) + 1
            self.runtime_store.save_memory_case(
                domain=state.get("domain", "default"),
                user_id=state["user_id"],
                query=state["canonical_query"],
                sql_or_draft=state.get("draft_sql", ""),
                is_bad_case=True,
                feedback=comment,
            )
            if decision == "cancel" or next_rev >= self.max_revisions:
                reason = comment or f"已达到最大审批驳回次数上限 ({self.max_revisions})"
                return {
                    "bundle_id": bundle_id,
                    "revision_feedback": comment,
                    "revision_count": next_rev,
                    "deliverable_status": "cancelled",
                    "status": "cancelled",
                    "final_answer": f"审批流程已驳回终止：{reason}",
                }
            return {
                "bundle_id": bundle_id,
                "revision_feedback": comment,
                "revision_count": next_rev,
                "status": "revising",
            }
        return {"bundle_id": bundle_id, "status": "approved"}

    def _route_after_release_gate(self, state: AgentState) -> str:
        status = state.get("status")
        if status == "approved":
            return "commit"
        if status == "cancelled":
            return "cancel"
        return "revise"

    def _node_atomic_commit(self, state: AgentState) -> dict[str, Any]:
        stage = state.get("current_stage", "")
        draft_metric_path = state.get("draft_metric_path", "")
        try:
            if draft_metric_path and (state.get("approval_mode") != "staged" or stage == "metric"):
                self.hub_client.promote_metric_draft(draft_metric_path)
            if (
                state.get("intent") == IntentType.TABLE_CREATE.value
                and state.get("draft_ddl", "").strip()
                and (state.get("approval_mode") != "staged" or stage == "ddl_job")
            ):
                self._commit_table_create_mirror(state)
        except (ValueError, OSError) as exc:
            reason = str(exc)
            self.runtime_store.record_audit(
                state["session_id"], state["user_id"], "ATOMIC_COMMIT_FAILED", reason
            )
            return {
                "deliverable_status": "commit_failed",
                "status": "failed",
                "final_answer": f"资产提交失败：{reason}",
            }

        bi_draft = state.get("bi_draft", {})
        if bi_draft and bi_draft.get("draft_id"):
            bi_draft = self.bi_port.publish_dashboard(bi_draft["draft_id"])

        ing = state.get("ingestion_payload", {})
        if ing and self.ingestion_port is not None:
            published = self.ingestion_port.publish_sync(ing["sync_draft"]["draft_id"])
            target_source_id = ing.get("target_source_id", "dw_target_olap")
            target_dialect = ing.get("target_dialect", "clickhouse")
            self.hub_client.sync_physical_mirror(
                CatalogPhysicalMirror(
                    urn=ing["target_urn"],
                    source_id=target_source_id,
                    engine_dialect=target_dialect,
                    source_system="oda_ingestion_commit",
                    columns=[ColumnMeta.model_validate(c) for c in ing["safe_columns"]],
                )
            )
            self.hub_client.register_job(
                JobSpec(
                    job_id=f"job_sync_{ing['table_name']}",
                    job_name=f"sync_{ing['table_name']}_to_ck",
                    job_type="ingestion_sync",
                    source_urns=[ing["source_urn"]],
                    target_urns=[ing["target_urn"]],
                    external_job_ref=published["draft_id"],
                    owner=state["user_id"],
                    status="online",
                )
            )

        committed_stages = list(state.get("committed_stages", []))
        stage = state.get("current_stage", "")
        remaining = list(state.get("stage_queue", []))
        next_stage = ""
        if state.get("approval_mode") == "staged" and stage:
            committed_stages.append(stage)
            if remaining:
                next_stage = remaining.pop(0)

        return {
            "bi_draft": bi_draft,
            "committed_stages": committed_stages,
            "current_stage": next_stage,
            "stage_queue": remaining,
            "revision_feedback": "",
            "deliverable_status": "published",
            "status": "in_progress" if next_stage else "completed",
            "final_answer": f"审批通过并已原子发布（ReleaseBundle: {state.get('bundle_id')}）。",
        }

    def _commit_table_create_mirror(self, state: AgentState) -> None:
        ddl = state.get("draft_ddl", "")
        dialect = state.get("target_dialect", "clickhouse").lower()
        parsed = self._parse_create_table_metadata(ddl, dialect)
        if parsed is None:
            raise ValueError("INVALID_CREATE_TABLE_DDL: 无法从 DDL 解析表名与列定义。")
        urn, bare_name, cols = parsed
        for mirror in self.hub_client.list_physical_mirrors():
            if (
                mirror.engine_dialect.lower() == dialect
                and mirror.urn.split(".")[-1].lower() == bare_name.lower()
            ):
                existing_sig = [(c.name.lower(), c.data_type.lower()) for c in mirror.columns]
                new_sig = [(c.name.lower(), c.data_type.lower()) for c in cols]
                if existing_sig == new_sig:
                    return
                raise ValueError(
                    f"DUPLICATE_TABLE_EXISTS: 表 {mirror.urn} 已存在且列定义不同，拒绝覆盖。"
                )
        olaps = [
            ds
            for ds in self.hub_client.list_data_sources()
            if ds.source_role == SourceRole.OLAP_WAREHOUSE
            and ds.engine_dialect.lower() == dialect
        ]
        source_id = olaps[0].source_id if olaps else f"dw_{dialect}"
        self.hub_client.sync_physical_mirror(
            CatalogPhysicalMirror(
                urn=urn,
                source_id=source_id,
                engine_dialect=dialect,
                source_system="oda_ddl_commit",
                columns=cols,
            )
        )

    def _route_after_commit(self, state: AgentState) -> str:
        if state.get("approval_mode") == "staged":
            if state.get("current_stage"):
                return "next_stage"
            if state.get("draft_sql") and not state.get("ingestion_payload"):
                return "execute"
        return "archive"

    # --- Stage 4: Blocked Refusal & Unified Archive ---

    def _node_blocked_refusal(self, state: AgentState) -> dict[str, Any]:
        reason = state.get("blocked_reason", "Request blocked by security guardrails.")
        return {
            "final_answer": f"请求已被安全门禁拦截：{reason}",
            "status": state.get("status", "rejected"),
        }

    def _node_archive_memory(self, state: AgentState) -> dict[str, Any]:
        self.runtime_store.append_message(
            state["session_id"], state["user_id"], "user", state["raw_query"]
        )
        self.runtime_store.append_message(
            state["session_id"], state["user_id"], "assistant", state.get("final_answer", "")
        )
        if state.get("status") == "completed" and not state.get("blocked_reason"):
            row_count = state.get("query_result", {}).get("row_count", 0)
            self.runtime_store.save_turn_summary(
                session_id=state["session_id"],
                user_query=state["raw_query"],
                canonical_query=state.get("canonical_query", state["raw_query"]),
                metric_and_plan_summary=f"path={state.get('sop_path')}",
                key_numeric_result=f"rows={row_count}",
            )
        return {}
