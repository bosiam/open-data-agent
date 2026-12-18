"""Stage 1c node mixin: complexity check, policy gate 2, dialect resolution, and staged queues."""

from __future__ import annotations

import os
from typing import Any

import sqlglot
from oda_core.models import (
    ColumnMeta,
    DataSource,
    EffectivePolicy,
    IntentType,
    MetricSpec,
    SopPath,
    SourceRole,
)
from oda_core.security import _to_sqlglot_dialect
from sqlglot import exp

from oda_agent.compiler import _extract_offline_metric_names, draft_ddl_from_user_spec
from oda_agent.nodes._base import GraphHostMixin
from oda_agent.offline_fallback import KNOWN_DIALECT_TOKENS
from oda_agent.state import _TABLE_RE, AgentState


class ComplexityMixin(GraphHostMixin):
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
            (d for d in KNOWN_DIALECT_TOKENS if d != "mysql" and d in q_low), ""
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
            target_urns = {str(t["urn"]) for t in tables if t.get("urn")}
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
