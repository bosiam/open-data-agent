"""LLM helper mixin backed exclusively by versioned prompts/*.md templates."""

from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from oda_core.models import IntentClassification, IntentType

from oda_agent.compiler import get_dialect_hints
from oda_agent.model_router import SYSTEM_LANGUAGE_RULE, ModelTier
from oda_agent.nodes._base import GraphHostMixin
from oda_agent.state import AgentState, strip_markdown_fences


class LlmHelpersMixin(GraphHostMixin):
    def _get_model(self, tier: ModelTier) -> Any | None:
        return self.tier_models.get(tier) or self.chat_model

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

    def _classify_intent_with_llm(self, query: str) -> IntentClassification | None:
        model = self._get_model("tier_fast")
        if model is None:
            return None
        prompt = self.prompts.render("intent_classify", raw_query=query)
        valid = {it.value for it in IntentType}
        try:
            resp = model.invoke([HumanMessage(content=prompt)])
            raw = strip_markdown_fences(str(resp.content))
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
            text = strip_markdown_fences(str(resp.content))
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
