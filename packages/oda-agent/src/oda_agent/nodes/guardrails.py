"""Stage 2b node mixin: unified 3-channel AST & policy guardrails."""

from __future__ import annotations

from typing import Any

from oda_core.models import (
    AllowedStatement,
    BlacklistRule,
    EffectivePolicy,
    IntentType,
    PolicyAction,
    SopPath,
)

from oda_agent.nodes._base import GraphHostMixin
from oda_agent.state import AgentState


class GuardrailsMixin(GraphHostMixin):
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
