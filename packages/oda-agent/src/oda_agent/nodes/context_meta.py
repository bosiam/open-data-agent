"""Stage 1b node mixin: context matching and grounded metadata Q&A delivery."""

from __future__ import annotations

from typing import Any

from oda_core.models import ContextRecallRequest, IntentType, SopPath

from oda_agent.nodes._base import GraphHostMixin
from oda_agent.state import AgentState


class ContextMetaMixin(GraphHostMixin):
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
