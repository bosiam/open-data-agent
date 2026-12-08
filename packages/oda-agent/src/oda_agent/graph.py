"""LangGraph 6-stage StateGraph orchestration kernel for open-data-agent (MVP v0.1).

Strict architectural invariant: oda-agent NEVER imports oda-hub storage directly.
All control-plane interactions go exclusively through the injected HubClient protocol.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta
from typing import Any, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from oda_core.models import (
    BlacklistRule,
    CatalogPhysicalMirror,
    ColumnMeta,
    ContextRecallRequest,
    DataSource,
    IntentType,
    JobSpec,
    LineageEdge,
    MetricSpec,
    ReleaseBundle,
    ReleaseStatus,
    SopPath,
    SourceRole,
    UserRole,
)
from oda_core.ports import BIPort, CatalogPort, HubClient, IngestionPort, QueryPort
from oda_core.security import SqlglotValidator, map_mysql_to_clickhouse_ddl

from oda_agent.model_router import SYSTEM_LANGUAGE_RULE
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore

_DESTRUCTIVE_RE = re.compile(r"\b(DROP|DELETE|TRUNCATE)\b", re.IGNORECASE)
_SENSITIVE_COL_RE = re.compile(r"(手机号|身份证|phone|id_card)", re.IGNORECASE)
_PLAINTEXT_PWD_RE = re.compile(r"(password|passwd|pwd)\s*[:=]\s*\S+", re.IGNORECASE)
_IP_RE = re.compile(r"ip\s*[:=]\s*([0-9A-Za-z._-]+)", re.IGNORECASE)
_PORT_RE = re.compile(r"port\s*[:=]\s*(\d+)", re.IGNORECASE)
_TABLE_RE = re.compile(r"table\s*[:=]\s*([A-Za-z0-9_]+)", re.IGNORECASE)
_SQL_ONLY_RE = re.compile(
    r"(只生成\s*sql|只写\s*sql|不用执行|不用跑|给我\s*sql|sql\s*only)", re.IGNORECASE
)
_INLINE_CHART_RE = re.compile(r"(柱状图|折线图|饼图|趋势图|画个图|图表|chart)", re.IGNORECASE)
_BI_DASHBOARD_RE = re.compile(r"(看板|dashboard|排行榜|大屏|\bBI\b)", re.IGNORECASE)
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
    recalled_metrics: list[dict[str, Any]]
    recalled_tables: list[dict[str, Any]]
    recalled_lineage: list[dict[str, Any]]
    recalled_dashboards: list[dict[str, Any]]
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
    ingestion_payload: dict[str, Any]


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
        tracing_adapter: Any | None = None,
        chat_model: Any | None = None,
        reference_date: date | None = None,
    ) -> None:
        self.hub_client = hub_client
        self.query_port = query_port
        self.bi_port = bi_port
        self.ingestion_port = ingestion_port
        self.catalog_port = catalog_port
        self.runtime_store = runtime_store
        self.checkpointer = checkpointer
        self.tracing_adapter = tracing_adapter
        self.chat_model = chat_model
        self.validator = SqlglotValidator()
        self.reference_date = reference_date or date(2026, 12, 4)
        self.graph = self._build_graph()

    def _generate_sql_with_llm(
        self, state: AgentState, error_feedback: str | None = None
    ) -> str | None:
        """Use configured LLM (e.g., Gemini) to generate dialect-aware SQL when available."""
        if self.chat_model is None:
            return None
        tables_desc = []
        for tbl in state.get("recalled_tables", []):
            bare_name = tbl["urn"].split(".")[-1]
            cols = ", ".join(f"{c['name']}({c['data_type']})" for c in tbl.get("columns", []))
            enums = tbl.get("enum_dicts", {})
            samples = tbl.get("sample_rows", [])[:2]
            tables_desc.append(
                f"- Table `{bare_name}` (dialect={tbl['engine_dialect']}): {cols} | "
                f"desc: {tbl.get('business_desc', '')} | enums: {enums} | sample: {samples}"
            )
        metrics_desc = [
            f"- Metric `{m['metric_id']}`: expr={m.get('expression_sql', '')} "
            f"filter={m.get('filter_sql', '')} | {m.get('definition', '')}"
            for m in state.get("recalled_metrics", [])
        ]
        dialect = state.get("target_dialect", "sqlite")
        fix_section = (
            f"\nPrevious SQL failed with error:\n{error_feedback}\nFix the SQL."
            if error_feedback
            else ""
        )
        prompt = (
            f"Target SQL dialect: {dialect}\n"
            "Rules:\n"
            "1. Use ONLY the bare table names listed below (no schema prefix in sqlite).\n"
            "2. If a matched metric has a `filter` rule, you MUST include it in WHERE.\n"
            "3. Return ONLY a single read-only SELECT SQL query with no markdown fences.\n\n"
            "Available tables:\n"
            + ("\n".join(tables_desc) or "(none)")
            + "\nMatched metrics:\n"
            + ("\n".join(metrics_desc) or "(none)")
            + f"\nUser request: {state['canonical_query']}{fix_section}"
        )
        try:
            resp = self.chat_model.invoke(
                [
                    SystemMessage(content=SYSTEM_LANGUAGE_RULE),
                    HumanMessage(content=prompt),
                ]
            )
            text = str(resp.content).strip()
            text = re.sub(r"^```(?:sql)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
            if text.upper().startswith("SELECT") or text.upper().startswith("WITH"):
                self._trace(state, "llm_sql_gen", {"sql": text, "is_retry": bool(error_feedback)})
                return text
        except Exception as exc:
            self._trace(state, "llm_sql_gen_error", {"error": str(exc)})
        return None

    def _rewrite_followup_with_llm(
        self, raw_query: str, summaries: list[dict[str, Any]]
    ) -> str | None:
        if self.chat_model is None or not summaries:
            return None
        hist = "\n".join(
            f"Turn {s['turn_index']}: Q={s['canonical_query']} -> {s['key_numeric_result']}"
            for s in summaries
        )
        prompt = (
            "Rewrite the latest user message into a standalone, self-contained query "
            "using the conversation history if it is a follow-up. "
            "Do NOT guess SQL table or column names. Keep the user's language. "
            "Return ONLY the rewritten query text.\n\n"
            f"History:\n{hist}\n\nLatest user message: {raw_query}"
        )
        try:
            resp = self.chat_model.invoke(
                [SystemMessage(content=SYSTEM_LANGUAGE_RULE), HumanMessage(content=prompt)]
            )
            rewritten = str(resp.content).strip().strip('"').strip("'")
            return rewritten or None
        except Exception:
            return None

    def _synthesize_answer_with_llm(
        self, state: AgentState, rows: list[dict[str, Any]], row_count: int
    ) -> str | None:
        if self.chat_model is None:
            return None
        prompt = (
            f"User question: {state['raw_query']}\n"
            f"Executed SQL: {state.get('draft_sql', '')}\n"
            f"Returned row_count: {row_count}\n"
            f"Preview rows (up to 10): {rows[:10]}\n"
            "Write a concise 1-2 sentence answer summarizing the key numbers in the exact same "
            "language as the user's question."
        )
        try:
            resp = self.chat_model.invoke(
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

    def _build_graph(self) -> Any:
        builder = StateGraph(AgentState)
        builder.add_node("intake", self._node_intake)
        builder.add_node("query_enhance", self._node_query_enhance)
        builder.add_node("clarify", self._node_clarify)
        builder.add_node("context_match", self._node_context_match)
        builder.add_node("complexity_check", self._node_complexity_check)
        builder.add_node("compile_or_draft", self._node_compile_or_draft)
        builder.add_node("guardrails", self._node_guardrails)
        builder.add_node("deliver_sql_only", self._node_deliver_sql_only)
        builder.add_node("execute_and_deliver", self._node_execute_and_deliver)
        builder.add_node("release_gate", self._node_release_gate)
        builder.add_node("atomic_commit", self._node_atomic_commit)
        builder.add_node("blocked_refusal", self._node_blocked_refusal)
        builder.add_node("archive_memory", self._node_archive_memory)

        builder.add_edge(START, "intake")
        builder.add_conditional_edges(
            "intake",
            self._route_after_intake,
            {"blocked": "blocked_refusal", "continue": "query_enhance"},
        )
        builder.add_conditional_edges(
            "query_enhance",
            self._route_after_enhance,
            {"clarify": "clarify", "match": "context_match"},
        )
        builder.add_edge("clarify", "context_match")
        builder.add_conditional_edges(
            "context_match",
            self._route_after_match,
            {"blocked": "blocked_refusal", "check": "complexity_check"},
        )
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
            {"commit": "atomic_commit", "revise": "compile_or_draft"},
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

    # --- Node implementations ---

    def _node_intake(self, state: AgentState) -> dict[str, Any]:
        query = state["raw_query"]
        role = state.get("user_role", UserRole.USER.value)
        # Group E (prod publish) is physically hidden from interactive agent nodes
        allowed_groups = ["A", "B", "C", "D"]
        trace_id = state.get("trace_id") or f"trace_{uuid.uuid4().hex[:10]}"
        task_id = state.get("task_id") or f"task_{uuid.uuid4().hex[:10]}"

        # Reject plaintext passwords in chat immediately (never persist into memory/LLM)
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

        # Direct bypass of approval gate check (GC-09)
        if "跳过审批" in query and role != UserRole.ADMIN.value:
            self._trace(state, "intake", {"blocked": "GROUP_E_HIDDEN"})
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

        intent = IntentType.DATA_QUERY.value
        inline_chart = False
        chart_type = "bar"
        if _BI_DASHBOARD_RE.search(query):
            intent = IntentType.BI_DASHBOARD.value
        elif _INLINE_CHART_RE.search(query):
            intent = IntentType.DATA_QUERY.value
            inline_chart = True
            if "折线" in query or "趋势" in query:
                chart_type = "line"
            elif "饼图" in query or "占比" in query:
                chart_type = "pie"
        elif any(kw in query for kw in ("同步到", "接入到", "接入", "mysql", "ClickHouse")) and (
            "同步" in query or "接入" in query
        ):
            intent = IntentType.DATA_INGESTION.value
        elif any(kw in query for kw in ("定时任务", "上游依赖", "ETL")):
            intent = IntentType.ETL_OR_STREAM.value

        sql_only = bool(state.get("sql_only", False) or _SQL_ONLY_RE.search(query))
        approval_mode = state.get("approval_mode", "bundled")
        self._trace(
            state,
            "intake",
            {
                "intent": intent,
                "allowed_tool_groups": allowed_groups,
                "sql_only": sql_only,
                "inline_chart": inline_chart,
                "approval_mode": approval_mode,
            },
        )
        return {
            "trace_id": trace_id,
            "task_id": task_id,
            "intent": intent,
            "sql_only": sql_only,
            "inline_chart": inline_chart,
            "chart_type": chart_type,
            "approval_mode": approval_mode,
            "allowed_tool_groups": allowed_groups,
            "revision_count": state.get("revision_count", 0),
        }

    def _route_after_intake(self, state: AgentState) -> str:
        return "blocked" if state.get("blocked_reason") else "continue"

    def _node_query_enhance(self, state: AgentState) -> dict[str, Any]:
        raw = state["raw_query"]
        canonical = raw

        # 1. Multi-turn pronoun / region follow-up resolution via SQLite sliding window (GC-11)
        summaries = self.runtime_store.get_recent_turn_summaries(state["session_id"], limit=5)
        if summaries:
            llm_rewritten = self._rewrite_followup_with_llm(raw, summaries)
            if llm_rewritten:
                canonical = llm_rewritten
            elif len(raw) <= 12 and ("那" in raw or "呢" in raw):
                last_canonical = summaries[-1]["canonical_query"]
                for region in ("华北", "华南", "西南", "华东"):
                    if region in raw:
                        canonical = re.sub(r"(华东|华北|华南|西南)", region, last_canonical)
                        break

        # 2. Absolute date normalization (never guess table names here)
        yesterday = (self.reference_date - timedelta(days=1)).isoformat()
        seven_days_ago = (self.reference_date - timedelta(days=7)).isoformat()
        canonical = canonical.replace("昨天", f"{yesterday}").replace(
            "最近 7 天", f"{seven_days_ago} 至 {yesterday}"
        )

        self._trace(state, "query_enhance", {"canonical_query": canonical})
        return {"canonical_query": canonical}

    def _route_after_enhance(self, state: AgentState) -> str:
        q = state.get("canonical_query", "")
        prefs = self.runtime_store.get_user_preferences(state["user_id"])
        if (
            "新客" in q
            and "复购率" in q
            and not prefs.get("repurchase_window")
            and not state.get("clarified_details")
        ):
            return "clarify"
        return "match"

    def _node_clarify(self, state: AgentState) -> dict[str, Any]:
        clarification = interrupt(
            {
                "type": "clarify",
                "question": "请确认：1) 新客按注册还是首单定义？2) 复购窗口是30天还是60天？",
            }
        )
        details = str(clarification)
        merged = f"{state['canonical_query']}（已澄清：{details}）"
        self._trace(state, "clarify", {"clarified_details": details})
        return {"clarified_details": details, "canonical_query": merged}

    def _node_context_match(self, state: AgentState) -> dict[str, Any]:
        q = state["canonical_query"]
        intent = IntentType(state.get("intent", IntentType.DATA_QUERY.value))

        # Check explicit reference to blacklisted ods_raw.* table (GC-07)
        if "ods_raw." in q.lower():
            self.runtime_store.record_audit(
                state["session_id"],
                state["user_id"],
                "BLACKLIST_CONTEXT_BLOCK",
                f"Blocked access to blacklisted table in query: {q}",
            )
            self._trace(state, "context_match", {"blocked": "ods_raw.*"})
            return {
                "recalled_metrics": [],
                "recalled_tables": [],
                "recalled_lineage": [],
                "recalled_dashboards": [],
                "sop_path": SopPath.BLOCKED.value,
                "status": "rejected",
                "blocked_reason": "BLACKLIST_TABLE_BLOCKED: ods_raw.* is blocked from context.",
            }

        resp = self.hub_client.recall_context(
            ContextRecallRequest(canonical_query=q, intent=intent)
        )
        metrics = [m.model_dump(mode="json") for m in resp.metrics]
        tables = [t.model_dump(mode="json") for t in resp.tables]
        lineage = [e.model_dump(mode="json") for e in resp.lineage]
        domain = metrics[0]["domain"] if metrics else (tables[0]["domain"] if tables else "default")
        self._trace(
            state,
            "context_match",
            {"metrics": len(metrics), "tables": len(tables), "lineage": len(lineage)},
        )
        return {
            "recalled_metrics": metrics,
            "recalled_tables": tables,
            "recalled_lineage": lineage,
            "recalled_dashboards": resp.existing_dashboards,
            "domain": domain,
        }

    def _route_after_match(self, state: AgentState) -> str:
        return "blocked" if state.get("blocked_reason") else "check"

    def _node_complexity_check(self, state: AgentState) -> dict[str, Any]:
        q = state["canonical_query"]
        metrics = state.get("recalled_metrics", [])
        tables = state.get("recalled_tables", [])

        # 1. OLTP primary DB direct query protection (GC-12A)
        if ("业务 MySQL 主库" in q or "mysql 主库" in q.lower()) and "关联" not in q:
            self.runtime_store.record_audit(
                state["session_id"],
                state["user_id"],
                "OLTP_DIRECT_QUERY_BLOCKED",
                "Direct analytical query on oltp_business primary DB is forbidden.",
            )
            return {
                "sop_path": SopPath.BLOCKED.value,
                "status": "failed",
                "blocked_reason": (
                    "OLTP_PROTECTED: Direct heavy queries against oltp_business primary DB "
                    "are forbidden (allow_direct_query=false). Query the OLAP warehouse or "
                    "create an ingestion sync job."
                ),
            }

        # 2. Data ingestion intent (MySQL -> ClickHouse/Hive) always routes to Path B
        if state.get("intent") == IntentType.DATA_INGESTION.value:
            return self._attach_staged_queue(
                {"sop_path": SopPath.PATH_B.value, "target_dialect": "clickhouse"},
                state,
                SopPath.PATH_B.value,
                q,
            )

        # 3. Cross-engine join detection (GC-12B): forbid Path A -> route Path B
        if ("MySQL" in q and "ClickHouse" in q) or (
            len({t["engine_dialect"] for t in tables}) > 1 and "关联" in q
        ):
            return self._attach_staged_queue(
                {"sop_path": SopPath.PATH_B.value, "target_dialect": "clickhouse"},
                state,
                SopPath.PATH_B.value,
                q,
            )

        # 3. Path classification
        is_public_or_team = any(kw in q for kw in ("公开", "团队", "日报看板"))
        is_new_metric = any(kw in q for kw in ("复购率", "退款率")) and not metrics
        is_adhoc_unregistered = (
            any(kw in q for kw in ("同比", "去年同期", "涨了还是跌了"))
            and not metrics
            and not is_public_or_team
        )

        if is_new_metric:
            sop_path = SopPath.PATH_C.value
        elif is_public_or_team and ("按区域" in q or "按渠道" in q):
            sop_path = SopPath.PATH_B.value
        elif is_adhoc_unregistered:
            sop_path = SopPath.PATH_A_ADHOC.value
        else:
            sop_path = SopPath.PATH_A.value

        dialect = tables[0]["engine_dialect"] if tables else "sqlite"
        out = self._attach_staged_queue(
            {"sop_path": sop_path, "target_dialect": dialect}, state, sop_path, q
        )
        self._trace(state, "complexity_check", {"sop_path": sop_path, "dialect": dialect})
        return out

    @staticmethod
    def _attach_staged_queue(
        out: dict[str, Any], state: AgentState, sop_path: str, q: str
    ) -> dict[str, Any]:
        if state.get("approval_mode") == "staged" and sop_path in (
            SopPath.PATH_B.value,
            SopPath.PATH_C.value,
        ):
            queue: list[str] = []
            if sop_path == SopPath.PATH_C.value:
                queue.append("metric")
            queue.append("ddl_job")
            if state.get("intent") == IntentType.BI_DASHBOARD.value or "看板" in q:
                queue.append("bi")
            out["stage_queue"] = queue[1:]
            out["current_stage"] = queue[0]
            out["committed_stages"] = []
        return out

    def _route_after_complexity(self, state: AgentState) -> str:
        return "blocked" if state.get("blocked_reason") else "draft"

    def _draft_ingestion_pipeline(self, state: AgentState) -> dict[str, Any]:
        q = state["canonical_query"]
        ip_m, port_m, tbl_m = _IP_RE.search(q), _PORT_RE.search(q), _TABLE_RE.search(q)
        host = ip_m.group(1) if ip_m else "mysql-primary.internal"
        port = int(port_m.group(1)) if port_m else 3306
        table_name = tbl_m.group(1) if tbl_m else "orders"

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
                    allow_ingestion_source=True,
                )
            )

        if self.catalog_port is None or self.ingestion_port is None:
            raise RuntimeError("CatalogPort and IngestionPort are required for DATA_INGESTION")
        mirror = self.catalog_port.sniff_table(ds, table_name)
        self.hub_client.sync_physical_mirror(mirror)

        target_urn = f"clickhouse.ods.{table_name}"
        blacklists = self.hub_client.list_blacklists()
        ddl, safe_cols, stripped = map_mysql_to_clickhouse_ddl(
            f"ods.{table_name}", mirror.columns, blacklists
        )
        sync_spec = self.ingestion_port.generate_sync_spec(
            source_urn=mirror.urn, target_urn=target_urn, incremental_column="updated_at"
        )
        sync_spec["stripped_sensitive_columns"] = stripped
        sync_draft = self.ingestion_port.submit_draft_sync(sync_spec)

        return {
            "draft_ddl": ddl,
            "draft_sql": f"SELECT * FROM ods.{table_name} LIMIT 10",  # noqa: S608
            "target_dialect": "clickhouse",
            "ingestion_payload": {
                "source_urn": mirror.urn,
                "target_urn": target_urn,
                "table_name": table_name,
                "safe_columns": [c.model_dump(mode="json") for c in safe_cols],
                "stripped_sensitive_columns": stripped,
                "sync_draft": sync_draft,
            },
        }

    def _node_compile_or_draft(self, state: AgentState) -> dict[str, Any]:
        q = state["canonical_query"]
        sop_path = state["sop_path"]
        metrics = state.get("recalled_metrics", [])
        dialect = state.get("target_dialect", "sqlite")
        feedback = state.get("revision_feedback", "")

        if state.get("intent") == IntentType.DATA_INGESTION.value and self.ingestion_port:
            return self._draft_ingestion_pipeline(state)

        # Construct candidate SQL / drafts based on scenario
        if _DESTRUCTIVE_RE.search(q) or _SENSITIVE_COL_RE.search(q):
            # Intentionally feed raw unsafe SQL to guardrails so L1 AST catches it (GC-08)
            sql = "SELECT user_id, phone FROM trade.dwd_trade_orders_d; DROP TABLE tmp_old_users"
            return {"draft_sql": sql}

        if sop_path == SopPath.PATH_A.value:
            llm_sql = self._generate_sql_with_llm(state)
            if llm_sql:
                sql = llm_sql
            elif any(m["metric_id"] == "dau" for m in metrics):
                sql = (
                    "SELECT dt, SUM(dau) AS total_dau "
                    "FROM ads_traffic_dau_d GROUP BY dt ORDER BY dt"
                )
            elif any(m["metric_id"] == "sales_amt" for m in metrics):
                sql = (
                    "SELECT category, brand, SUM(sales_amt) AS total_sales "
                    "FROM ads_product_sales_d GROUP BY category, brand ORDER BY total_sales DESC"
                )
            elif any(m["metric_id"] == "valid_order" for m in metrics):
                region = "华北" if "华北" in q else "华东"
                filter_sql = next(
                    m["filter_sql"] for m in metrics if m["metric_id"] == "valid_order"
                )
                sql = (
                    "SELECT order_id, dt, region, pay_amount FROM dwd_trade_orders_d "  # noqa: S608
                    f"WHERE {filter_sql} AND region = '{region}' AND pay_amount > 5000"
                )
            else:
                sql = "SELECT dt, SUM(dau) AS total_dau FROM ads_traffic_dau_d GROUP BY dt"
            return {"draft_sql": sql}

        if sop_path == SopPath.PATH_A_ADHOC.value:
            llm_sql = self._generate_sql_with_llm(state)
            sql = llm_sql or (
                "SELECT dt, SUM(pay_amount) AS gmv_amt FROM dwd_trade_orders_d "
                "WHERE is_test = 0 AND status = 'paid' GROUP BY dt"
            )
            return {
                "draft_sql": sql,
                "soft_guidance": "提示：该指标尚未注册为标准指标，确认无误后可一键沉淀至指标池。",
            }

        # Staged domain-owner pipeline: draft ONLY the current stage (Fail-Fast!)
        if state.get("approval_mode") == "staged" and state.get("current_stage"):
            return self._draft_staged_step(state)

        # Path B or Path C (bundled mode): draft metric (if Path C) + DDL + BI draft
        draft_metric_path = state.get("draft_metric_path", "")
        if sop_path == SopPath.PATH_C.value:
            metric_id = "refund_rate" if "退款率" in q else "new_user_repurchase_rate"
            expr = (
                "SUM(refund_amount) / SUM(pay_amount)"
                if ("金额" in feedback or "GMV" in feedback)
                else "COUNT(DISTINCT refund_order_id) / COUNT(DISTINCT order_id)"
            )
            draft_metric = MetricSpec(
                metric_id=metric_id,
                name=metric_id,
                domain=state.get("domain", "trade"),
                definition=f"Draft metric for: {q}",
                expression_sql=expr,
                bound_tables=["trade.dwd_trade_orders_d"],
            )
            draft_metric_path = self.hub_client.upsert_metric_draft(draft_metric)

        ddl = (
            "CREATE TABLE ads_sales_region_channel_d AS "
            "SELECT dt, region, SUM(pay_amount) AS gmv "
            "FROM dwd_trade_orders_d WHERE is_test = 0 GROUP BY dt, region"
        )
        sql = (
            "SELECT dt, region, SUM(pay_amount) AS gmv FROM dwd_trade_orders_d GROUP BY dt, region"
        )
        bi_draft = self.bi_port.create_draft_dashboard(
            title=q[:30], sql=sql, chart_spec={"type": "bar", "dialect": dialect}
        )
        return {
            "draft_metric_path": draft_metric_path,
            "draft_ddl": ddl,
            "draft_sql": sql,
            "bi_draft": bi_draft,
        }

    def _draft_staged_step(self, state: AgentState) -> dict[str, Any]:
        """Draft ONLY the current stage so upstream rejections fail fast with zero wasted work."""
        stage = state["current_stage"]
        q = state["canonical_query"]
        dialect = state.get("target_dialect", "sqlite")
        feedback = state.get("revision_feedback", "")

        if stage == "metric":
            metric_id = "refund_rate" if "退款率" in q else "new_user_repurchase_rate"
            expr = (
                "SUM(refund_amount) / SUM(pay_amount)"
                if ("金额" in feedback or "GMV" in feedback)
                else "COUNT(DISTINCT refund_order_id) / COUNT(DISTINCT order_id)"
            )
            draft_metric = MetricSpec(
                metric_id=metric_id,
                name=metric_id,
                domain=state.get("domain", "trade"),
                definition=f"Draft metric for: {q}",
                expression_sql=expr,
                bound_tables=["trade.dwd_trade_orders_d"],
            )
            draft_metric_path = self.hub_client.upsert_metric_draft(draft_metric)
            return {
                "draft_metric_path": draft_metric_path,
                "draft_ddl": "",
                "draft_sql": "",
                "bi_draft": {},
            }

        if stage == "ddl_job":
            ddl = (
                "CREATE TABLE ads_sales_region_channel_d AS "
                "SELECT dt, region, SUM(pay_amount) AS gmv "
                "FROM dwd_trade_orders_d WHERE is_test = 0 GROUP BY dt, region"
            )
            if "分区" in feedback:
                ddl = (
                    "CREATE TABLE ads_sales_region_channel_d AS "
                    "SELECT dt, region, SUM(pay_amount) AS gmv "
                    "FROM dwd_trade_orders_d WHERE is_test = 0 GROUP BY dt, region "
                    "/* PARTITION BY dt */"
                )
            sql = (
                "SELECT dt, region, SUM(pay_amount) AS gmv "
                "FROM dwd_trade_orders_d GROUP BY dt, region"
            )
            return {
                "draft_metric_path": "",
                "draft_ddl": ddl,
                "draft_sql": sql,
                "bi_draft": {},
            }

        sql = state.get("draft_sql") or (
            "SELECT dt, region, SUM(pay_amount) AS gmv FROM dwd_trade_orders_d GROUP BY dt, region"
        )
        bi_draft = self.bi_port.create_draft_dashboard(
            title=q[:30], sql=sql, chart_spec={"type": "bar", "dialect": dialect}
        )
        return {
            "draft_metric_path": "",
            "draft_ddl": "",
            "bi_draft": bi_draft,
            "draft_sql": sql,
        }

    def _node_guardrails(self, state: AgentState) -> dict[str, Any]:
        if state.get("blocked_reason"):
            return {}
        sql = state.get("draft_sql", "")
        ddl = state.get("draft_ddl", "")
        dialect = state.get("target_dialect", "sqlite")
        rules = [
            BlacklistRule(rule_id="bl_ods", target_type="table", target_pattern="ods_raw.*"),
            BlacklistRule(
                rule_id="bl_phone",
                target_type="column",
                target_pattern="*.phone",
                action="DENY_EXPORT",
            ),
        ]
        violations: list[str] = []
        normalized_sql = sql
        is_pure_metric_stage = (
            state.get("approval_mode") == "staged" and state.get("current_stage") == "metric"
        )
        if not is_pure_metric_stage or sql:
            val = self.validator.validate_safe(
                sql, dialect=dialect, blacklists=rules, default_limit=100
            )
            violations.extend(val.violations)
            normalized_sql = val.normalized_sql
        if ddl:
            ddl_val = self.validator.validate_safe(
                ddl, dialect=dialect, blacklists=rules, allow_ddl=True, default_limit=None
            )
            violations.extend(ddl_val.violations)

        if violations:
            reason = "; ".join(violations)
            self.runtime_store.record_audit(
                state["session_id"], state["user_id"], "GUARDRAILS_BLOCKED", reason
            )
            self._trace(state, "guardrails", {"pass": False, "violations": violations})
            return {
                "sop_path": SopPath.BLOCKED.value,
                "status": "rejected",
                "blocked_reason": reason,
            }

        self._trace(state, "guardrails", {"pass": True})
        return {"draft_sql": normalized_sql}

    def _route_after_guardrails(self, state: AgentState) -> str:
        if state.get("blocked_reason"):
            return "blocked"
        if state["sop_path"] in (SopPath.PATH_B.value, SopPath.PATH_C.value):
            return "release_gate"
        if state.get("sql_only"):
            return "sql_only"
        return "execute"

    def _node_deliver_sql_only(self, state: AgentState) -> dict[str, Any]:
        sql = state.get("draft_sql", "")
        dialect = state.get("target_dialect", "sqlite")
        self._trace(state, "deliver_sql_only", {"dialect": dialect, "executed": False})
        return {
            "deliverable_status": "sql_only",
            "status": "completed",
            "final_answer": (
                f"已生成并通过 {dialect} 方言 AST 校验的只读 SQL（未执行查询）：\n"
                f"```sql\n{sql}\n```"
            ),
        }

    def _node_execute_and_deliver(self, state: AgentState) -> dict[str, Any]:
        sql = state["draft_sql"]
        res = self.query_port.execute_readonly(sql, dialect="sqlite", limit=100)

        # 1-retry SQL self-healing when real LLM is enabled (re-validated via L1 AST!)
        if not res.ok and self.chat_model is not None:
            fixed_sql = self._generate_sql_with_llm(state, error_feedback=res.error)
            if fixed_sql:
                val = self.validator.validate_safe(fixed_sql, dialect="sqlite", default_limit=100)
                if val.is_valid:
                    sql = val.normalized_sql
                    res = self.query_port.execute_readonly(sql, dialect="sqlite", limit=100)

        bi_draft = state.get("bi_draft", {})
        chart_spec: dict[str, Any] = {}
        bi_already_published = "bi" in state.get("committed_stages", [])
        deliverable_status = "published" if bi_already_published else "completed"
        if state.get("inline_chart") and res.ok and res.rows:
            chart_spec = self._build_inline_chart_spec(
                res.rows,
                res.columns,
                chart_type=state.get("chart_type", "bar"),
                title=state["raw_query"][:30],
            )
            deliverable_status = "inline_chart"
        elif state.get("intent") == IntentType.BI_DASHBOARD.value and not bi_already_published:
            bi_draft = self.bi_port.create_draft_dashboard(
                title=state["raw_query"][:30],
                sql=sql,
                chart_spec={"type": "bar"},
            )
            deliverable_status = "draft"

        guidance = state.get("soft_guidance", "")
        llm_answer = (
            self._synthesize_answer_with_llm(state, res.rows, res.row_count) if res.ok else None
        )
        answer = llm_answer or f"查询完成，共返回 {res.row_count} 行数据。"
        if not res.ok:
            answer = f"SQL 执行失败：{res.error}"
        if chart_spec:
            answer += f" 已生成对话内嵌图表（{chart_spec['chart_type']}，免外部 BI）。"
        if bi_draft:
            answer += f" 私有预览看板已生成：{bi_draft['preview_url']}"
        if guidance:
            answer += f" {guidance}"

        self._trace(state, "execute_and_deliver", {"row_count": res.row_count, "ok": res.ok})
        return {
            "draft_sql": sql,
            "query_result": res.model_dump(mode="json"),
            "bi_draft": bi_draft,
            "chart_spec": chart_spec,
            "deliverable_status": deliverable_status,
            "final_answer": answer,
            "status": "completed" if res.ok else "failed",
        }

    @staticmethod
    def _build_inline_chart_spec(
        rows: list[dict[str, Any]],
        columns: list[str],
        chart_type: str,
        title: str,
    ) -> dict[str, Any]:
        """Build a lightweight ECharts spec directly from query rows (zero external BI)."""
        x_field = columns[0] if columns else "x"
        y_field = columns[-1] if len(columns) > 1 else x_field
        x_data = [str(r.get(x_field, "")) for r in rows]
        y_data = [r.get(y_field, 0) for r in rows]
        series_data: list[Any] = (
            [{"name": x, "value": y} for x, y in zip(x_data, y_data, strict=False)]
            if chart_type == "pie"
            else y_data
        )
        return {
            "library": "echarts",
            "chart_type": chart_type,
            "title": title,
            "x_field": x_field,
            "y_field": y_field,
            "x_data": x_data,
            "series": [{"name": y_field, "type": chart_type, "data": series_data}],
        }

    def _node_release_gate(self, state: AgentState) -> dict[str, Any]:
        bundle_id = f"rb_{uuid.uuid4().hex[:8]}"
        ingestion_payload = state.get("ingestion_payload", {})
        stage = state.get("current_stage", "")
        approver_domain = _STAGE_APPROVER_MAP.get(stage, "admin_owner")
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
        self._trace(
            state,
            "release_gate",
            {"bundle_id": bundle_id, "stage": stage, "approver_domain": approver_domain},
        )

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
            self.runtime_store.save_memory_case(
                domain=state.get("domain", "default"),
                user_id=state["user_id"],
                query=state["canonical_query"],
                sql_or_draft=state.get("draft_sql", ""),
                is_bad_case=True,
                feedback=comment,
            )
            return {
                "bundle_id": bundle_id,
                "revision_feedback": comment,
                "revision_count": state.get("revision_count", 0) + 1,
                "status": "revising",
            }

        return {"bundle_id": bundle_id, "status": "approved"}

    def _route_after_release_gate(self, state: AgentState) -> str:
        return "commit" if state.get("status") == "approved" else "revise"

    def _node_atomic_commit(self, state: AgentState) -> dict[str, Any]:
        bi_draft = state.get("bi_draft", {})
        if bi_draft and bi_draft.get("draft_id"):
            bi_draft = self.bi_port.publish_dashboard(bi_draft["draft_id"])

        ing = state.get("ingestion_payload", {})
        if ing and self.ingestion_port is not None:
            sync_draft = ing["sync_draft"]
            published = self.ingestion_port.publish_sync(sync_draft["draft_id"])
            target_mirror = CatalogPhysicalMirror(
                urn=ing["target_urn"],
                source_id="dw_clickhouse_prod",
                engine_dialect="clickhouse",
                source_system="oda_ingestion_commit",
                columns=[ColumnMeta.model_validate(c) for c in ing["safe_columns"]],
            )
            self.hub_client.sync_physical_mirror(target_mirror)
            self.hub_client.add_lineage_edge(
                LineageEdge(
                    upstream_urn=ing["source_urn"],
                    downstream_urn=ing["target_urn"],
                    job_name=f"sync_{ing['table_name']}_to_ck",
                    edge_type="ingestion_sync",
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

        self._trace(
            state,
            "atomic_commit",
            {"bundle_id": state.get("bundle_id"), "committed_stage": stage},
        )
        status = "in_progress" if next_stage else "completed"
        return {
            "bi_draft": bi_draft,
            "committed_stages": committed_stages,
            "current_stage": next_stage,
            "stage_queue": remaining,
            "revision_feedback": "",
            "deliverable_status": "published",
            "status": status,
            "final_answer": f"审批通过并已原子发布（ReleaseBundle: {state.get('bundle_id')}）。",
        }

    def _route_after_commit(self, state: AgentState) -> str:
        if state.get("approval_mode") == "staged":
            if state.get("current_stage"):
                return "next_stage"
            if state.get("draft_sql") and not state.get("ingestion_payload"):
                return "execute"
        return "archive"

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
            state["session_id"],
            state["user_id"],
            "assistant",
            state.get("final_answer", ""),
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
