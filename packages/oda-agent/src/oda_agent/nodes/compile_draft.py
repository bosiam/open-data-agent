"""Stage 2a node mixin: SQL compilation, metric/DDL/BI drafting, and ingestion pipelines."""

from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.types import interrupt
from oda_core.models import (
    ContextRecallRequest,
    DataSource,
    IntentType,
    MetricSpec,
    SopPath,
    SourceRole,
)
from oda_core.security import map_mysql_to_clickhouse_ddl

from oda_agent.compiler import (
    compile_metric_sql,
    draft_ddl_and_query_from_tables,
    draft_ddl_from_user_spec,
    draft_metric_spec_fields,
    get_dialect_hints,
)
from oda_agent.model_router import SYSTEM_LANGUAGE_RULE
from oda_agent.nodes._base import GraphHostMixin
from oda_agent.offline_fallback import is_offline_destructive_intent
from oda_agent.state import _IP_RE, _PORT_RE, _TABLE_RE, AgentState, strip_markdown_fences


class CompileDraftMixin(GraphHostMixin):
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

        if self._get_model("tier_sql") is None and is_offline_destructive_intent(q):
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
                raw = strip_markdown_fences(str(resp.content))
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
                raw = strip_markdown_fences(str(resp.content))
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
