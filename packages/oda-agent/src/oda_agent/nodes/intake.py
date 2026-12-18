"""Stage 1a node mixin: intake, chitchat delivery, query enhancement, and clarification."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from langgraph.types import interrupt
from oda_core.models import (
    ContextRecallRequest,
    EffectivePolicy,
    IntentClassification,
    IntentType,
    SopPath,
    SourceRole,
    UserRole,
)
from oda_core.policy import extract_requested_time_range_days

from oda_agent.compiler import resolve_enum_followup
from oda_agent.nodes._base import GraphHostMixin
from oda_agent.offline_fallback import offline_classify_intent
from oda_agent.state import _PLAINTEXT_PWD_RE, AgentState


class IntakeMixin(GraphHostMixin):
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

    def _classify_intent(self, query: str) -> IntentClassification:
        llm_res = self._classify_intent_with_llm(query)
        if llm_res is not None:
            return llm_res
        return offline_classify_intent(query)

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
