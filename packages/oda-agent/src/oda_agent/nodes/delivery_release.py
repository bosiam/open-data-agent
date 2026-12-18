"""Stage 3 & 4 node mixin: SQL delivery, execution, release gate, atomic commit, and archive."""

from __future__ import annotations

import uuid
from typing import Any

from langgraph.types import interrupt
from oda_core.models import (
    CatalogPhysicalMirror,
    ColumnMeta,
    IntentType,
    JobSpec,
    ReleaseBundle,
    ReleaseStatus,
    SourceRole,
)

from oda_agent.compiler import build_inline_chart_spec
from oda_agent.nodes._base import GraphHostMixin
from oda_agent.state import _STAGE_APPROVER_MAP, AgentState


class DeliveryReleaseMixin(GraphHostMixin):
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
