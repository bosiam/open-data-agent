"""Declarative governance policy engine (scope merger + semantic & SQL AST policy gates)."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

import sqlglot
from sqlglot import exp

from oda_core.models import (
    AllowedStatement,
    AssetStatus,
    BlacklistRule,
    EffectivePolicy,
    GovernanceRule,
    MergeStrategy,
    PolicyAction,
    PolicyEvaluationResult,
    PolicyStage,
    PolicyViolation,
    QueryExplainResult,
    RuleScope,
)
from oda_core.security import SqlglotValidator, _to_sqlglot_dialect

_SCOPE_ORDER: dict[RuleScope, int] = {
    RuleScope.GLOBAL: 0,
    RuleScope.DOMAIN: 1,
    RuleScope.ROLE: 2,
    RuleScope.DATASOURCE: 3,
    RuleScope.TABLE: 4,
}

_ACTION_SEVERITY: dict[PolicyAction, int] = {
    PolicyAction.AUTO_REWRITE: 1,
    PolicyAction.WARN: 2,
    PolicyAction.FEEDBACK_RETRY: 3,
    PolicyAction.BLOCK: 4,
}

_DEFAULT_ACTIONS: dict[str, PolicyAction] = {
    "max_time_range_days": PolicyAction.BLOCK,
    "max_join_tables": PolicyAction.FEEDBACK_RETRY,
    "max_subquery_depth": PolicyAction.FEEDBACK_RETRY,
    "default_limit": PolicyAction.AUTO_REWRITE,
    "max_limit": PolicyAction.AUTO_REWRITE,
    "max_estimated_rows": PolicyAction.BLOCK,
    "forbid_select_star": PolicyAction.FEEDBACK_RETRY,
    "forbid_cartesian_join": PolicyAction.BLOCK,
    "require_partition_filter": PolicyAction.FEEDBACK_RETRY,
    "forbid_oltp_direct_query": PolicyAction.BLOCK,
    "blocked_table_patterns": PolicyAction.BLOCK,
    "blocked_column_patterns": PolicyAction.BLOCK,
}

_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
_CN_NUM_MAP = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}
_REL_SPAN_RE = re.compile(
    r"(?:最近|近|过去|last|past)\s*"
    r"(\d+|[一二两三四五六七八九十]+|半)\s*(?:个)?"
    r"(年|月|周|天|日|years?|months?|weeks?|days?)",
    re.IGNORECASE,
)


def _parse_cn_or_int(num_str: str) -> float | None:
    if num_str == "半":
        return 0.5
    if num_str.isdigit():
        return float(num_str)
    return float(_CN_NUM_MAP[num_str]) if num_str in _CN_NUM_MAP else None


def extract_requested_time_range_days(
    query: str, reference_date: date | None = None
) -> int | None:
    """Extract requested time-span in days from ISO date pairs or relative spans."""
    _ = reference_date
    iso_dates: list[date] = []
    for raw in _ISO_DATE_RE.findall(query):
        try:
            iso_dates.append(date.fromisoformat(raw))
        except ValueError:
            continue
    if len(iso_dates) >= 2:
        span = (max(iso_dates) - min(iso_dates)).days + 1
        return max(span, 1)

    m = _REL_SPAN_RE.search(query)
    if m:
        val = _parse_cn_or_int(m.group(1))
        unit = m.group(2).lower()
        if val is not None:
            if unit.startswith(("年", "year")):
                return max(int(round(val * 365)), 1)
            if unit.startswith(("月", "month")):
                return max(int(round(val * 30)), 1)
            if unit.startswith(("周", "week")):
                return max(int(round(val * 7)), 1)
            return max(int(round(val)), 1)

    if any(kw in query for kw in ("昨天", "昨日", "今天", "今日", "yesterday", "today")):
        return 1
    if len(iso_dates) == 1:
        return 1
    return None


def derive_blacklist_rules(rules: list[GovernanceRule]) -> list[BlacklistRule]:
    """Project blocked_table_patterns / blocked_column_patterns into legacy BlacklistRule list."""
    derived: list[BlacklistRule] = []
    seen: set[tuple[str, str]] = set()
    for rule in rules:
        if not rule.enabled:
            continue
        domain = rule.target if rule.scope == RuleScope.DOMAIN else "default"
        for idx, pat in enumerate(rule.constraints.get("blocked_table_patterns") or []):
            key = ("table", str(pat))
            if key not in seen:
                seen.add(key)
                derived.append(
                    BlacklistRule(
                        rule_id=f"{rule.rule_id}_tbl_{idx}",
                        domain=domain,
                        target_type="table",
                        target_pattern=str(pat),
                        sensitivity_level="L4",
                        action="BLOCK_CONTEXT",
                        status=AssetStatus.ACTIVE,
                    )
                )
        for idx, pat in enumerate(rule.constraints.get("blocked_column_patterns") or []):
            key = ("column", str(pat))
            if key not in seen:
                seen.add(key)
                derived.append(
                    BlacklistRule(
                        rule_id=f"{rule.rule_id}_col_{idx}",
                        domain=domain,
                        target_type="column",
                        target_pattern=str(pat),
                        sensitivity_level="L4",
                        action="DENY_EXPORT",
                        status=AssetStatus.ACTIVE,
                    )
                )
    return derived


def _rule_matches_context(
    rule: GovernanceRule,
    domain: str | None,
    role: str | None,
    datasource_id: str | None,
    table_urns: set[str],
) -> bool:
    if not rule.enabled:
        return False
    if rule.scope == RuleScope.GLOBAL:
        return True
    if rule.scope == RuleScope.DOMAIN:
        return bool(domain and rule.target.lower() == domain.lower())
    if rule.scope == RuleScope.ROLE:
        return bool(role and rule.target.lower() == role.lower())
    if rule.scope == RuleScope.DATASOURCE:
        return bool(datasource_id and rule.target.lower() == datasource_id.lower())
    if rule.scope == RuleScope.TABLE:
        return rule.target in table_urns or rule.target.split(".")[-1] in {
            u.split(".")[-1] for u in table_urns
        }
    return False


def _merge_scalar(
    current: Any, incoming: Any, strategy: MergeStrategy, *, is_bool: bool = False
) -> Any:
    if incoming is None:
        return current
    if current is None or strategy == MergeStrategy.SPECIFIC_WINS:
        return incoming
    if is_bool:
        return bool(current) or bool(incoming)
    return min(int(current), int(incoming))


def _subquery_depth(node: exp.Expr, current: int = 0) -> int:
    max_depth = current
    for child in node.iter_expressions():
        inc = 1 if isinstance(child, (exp.Subquery, exp.CTE)) else 0
        depth = _subquery_depth(child, current + inc)
        if depth > max_depth:
            max_depth = depth
    return max_depth


def _has_cartesian_join(stmt: exp.Expr) -> bool:
    for join in stmt.find_all(exp.Join):
        if join.args.get("on") is None and not join.args.get("using"):
            return True
    return False


def _extract_limit_value(stmt: exp.Select) -> int | None:
    limit_expr = stmt.args.get("limit")
    if limit_expr is None:
        return None
    expr_val = getattr(limit_expr, "expression", None)
    if isinstance(expr_val, exp.Literal) and expr_val.is_int:
        return int(expr_val.this)
    return None


def _pick_highest_action(violations: list[PolicyViolation]) -> PolicyAction | None:
    if not violations:
        return None
    return max((v.action for v in violations), key=lambda a: _ACTION_SEVERITY[a])


class DefaultPolicyEngine:
    """Pure-Python + sqlglot implementation of PolicyEnginePort."""

    def __init__(self, validator: SqlglotValidator | None = None) -> None:
        self._validator = validator or SqlglotValidator()

    def resolve_effective_policy(
        self,
        rules: list[GovernanceRule],
        *,
        domain: str | None = None,
        role: str | None = None,
        datasource_id: str | None = None,
        table_urns: list[str] | None = None,
    ) -> EffectivePolicy:
        urn_set = set(table_urns or [])
        matched = [
            r
            for r in rules
            if _rule_matches_context(r, domain, role, datasource_id, urn_set)
        ]
        matched.sort(key=lambda r: _SCOPE_ORDER[r.scope])

        state: dict[str, Any] = {
            "max_time_range_days": 365,
            "max_join_tables": 4,
            "max_subquery_depth": 3,
            "default_limit": 100,
            "max_limit": 5000,
            "max_estimated_rows": None,
            "forbid_select_star": True,
            "forbid_cartesian_join": True,
            "require_partition_filter": False,
            "partition_columns": ["dt"],
            "forbid_oltp_direct_query": True,
        }
        blocked_tables: list[str] = []
        blocked_cols: list[str] = []
        actions = dict(_DEFAULT_ACTIONS)
        applied_ids: list[str] = []

        for rule in matched:
            applied_ids.append(rule.rule_id)
            self._apply_rule_constraints(rule, state, blocked_tables, blocked_cols)
            for key, act in rule.actions.items():
                actions[key] = act

        return EffectivePolicy(
            **state,
            blocked_table_patterns=blocked_tables,
            blocked_column_patterns=blocked_cols,
            actions=actions,
            applied_rule_ids=applied_ids,
        )

    @staticmethod
    def _union_patterns(target: list[str], items: list[Any] | None) -> None:
        for pat in items or []:
            val = str(pat)
            if val not in target:
                target.append(val)

    @classmethod
    def _apply_rule_constraints(
        cls,
        rule: GovernanceRule,
        state: dict[str, Any],
        blocked_tables: list[str],
        blocked_cols: list[str],
    ) -> None:
        strat = rule.merge_strategy
        c = rule.constraints
        for num_key in (
            "max_time_range_days",
            "max_join_tables",
            "max_subquery_depth",
            "default_limit",
            "max_limit",
            "max_estimated_rows",
        ):
            if num_key in c:
                state[num_key] = _merge_scalar(state[num_key], c[num_key], strat)
        for bool_key in (
            "forbid_select_star",
            "forbid_cartesian_join",
            "require_partition_filter",
            "forbid_oltp_direct_query",
        ):
            if bool_key in c:
                state[bool_key] = _merge_scalar(state[bool_key], c[bool_key], strat, is_bool=True)
        if "partition_columns" in c and isinstance(c["partition_columns"], list):
            if strat == MergeStrategy.SPECIFIC_WINS:
                state["partition_columns"] = [str(col) for col in c["partition_columns"]]
            else:
                cls._union_patterns(state["partition_columns"], c["partition_columns"])
        # Hard security redlines: ALWAYS tighten_only (union)
        cls._union_patterns(blocked_tables, c.get("blocked_table_patterns"))
        cls._union_patterns(blocked_cols, c.get("blocked_column_patterns"))

    def compute_global_time_range_ceiling(
        self,
        rules: list[GovernanceRule],
        *,
        role: str | None = None,
    ) -> int | None:
        base = self.resolve_effective_policy(rules, role=role)
        ceiling = base.max_time_range_days
        if ceiling is None:
            return None
        for rule in rules:
            if not rule.enabled:
                continue
            local_days = rule.constraints.get("max_time_range_days")
            if isinstance(local_days, int) and local_days > ceiling:
                ceiling = local_days
        return ceiling

    def evaluate_semantic(
        self,
        query: str,
        time_range_days: int | None,
        policy: EffectivePolicy,
        *,
        stage: str = "PRE_SEMANTIC",
    ) -> PolicyEvaluationResult:
        _ = query
        ps = PolicyStage(stage)
        violations: list[PolicyViolation] = []
        if (
            time_range_days is not None
            and policy.max_time_range_days is not None
            and time_range_days > policy.max_time_range_days
        ):
            action = policy.actions.get("max_time_range_days", PolicyAction.BLOCK)
            violations.append(
                PolicyViolation(
                    rule_id=policy.applied_rule_ids[-1] if policy.applied_rule_ids else "policy",
                    constraint_key="max_time_range_days",
                    stage=ps,
                    action=action,
                    message=(
                        f"MAX_TIME_RANGE_VIOLATION: 查询时间跨度约 {time_range_days} 天，"
                        f"超过允许上限 {policy.max_time_range_days} 天。"
                    ),
                    suggestion=f"请将查询时间范围缩小至 {policy.max_time_range_days} 天以内。",
                )
            )
        highest = _pick_highest_action(violations)
        return PolicyEvaluationResult(
            passed=len(violations) == 0,
            action=highest,
            violations=violations,
            applied_rule_ids=list(policy.applied_rule_ids),
        )

    def evaluate_sql_ast(
        self,
        sql: str,
        dialect: str,
        policy: EffectivePolicy,
        *,
        blacklists: list[BlacklistRule] | None = None,
        allow_ddl: bool = False,
        explain_result: QueryExplainResult | None = None,
        allowed_statements: frozenset[AllowedStatement] | None = None,
    ) -> PolicyEvaluationResult:
        combined_blacklists = list(blacklists or [])
        for idx, pat in enumerate(policy.blocked_table_patterns):
            combined_blacklists.append(
                BlacklistRule(rule_id=f"pol_tbl_{idx}", target_type="table", target_pattern=pat)
            )
        for idx, pat in enumerate(policy.blocked_column_patterns):
            combined_blacklists.append(
                BlacklistRule(rule_id=f"pol_col_{idx}", target_type="column", target_pattern=pat)
            )

        base_val = self._validator.validate_safe(
            sql,
            dialect=dialect,
            blacklists=combined_blacklists,
            allow_ddl=allow_ddl,
            default_limit=None,
            allowed_statements=allowed_statements,
        )
        violations: list[PolicyViolation] = [
            PolicyViolation(
                rule_id="security_core",
                constraint_key="security_core",
                stage=PolicyStage.POST_AST,
                action=PolicyAction.BLOCK,
                message=msg,
            )
            for msg in base_val.violations
        ]
        if violations:
            return PolicyEvaluationResult(
                passed=False,
                action=PolicyAction.BLOCK,
                normalized_sql=sql,
                violations=violations,
                applied_rule_ids=list(policy.applied_rule_ids),
            )

        parse_dialect = _to_sqlglot_dialect(dialect)
        stmts = [s for s in sqlglot.parse(sql, read=parse_dialect) if s is not None]
        warnings: list[str] = []
        normalized_sql = sql

        if (
            len(stmts) == 1
            and isinstance(stmts[0], exp.Select)
            and not allow_ddl
            and (allowed_statements is None or AllowedStatement.SELECT in allowed_statements)
        ):
            stmt = stmts[0]
            self._check_select_ast(stmt, policy, violations)
            stmt = self._apply_limit_policy(stmt, policy, violations, warnings)
            normalized_sql = stmt.sql(dialect=parse_dialect)

        if (
            policy.max_estimated_rows is not None
            and explain_result is not None
            and explain_result.estimated_rows > policy.max_estimated_rows
        ):
            violations.append(
                PolicyViolation(
                    rule_id="explain_guard",
                    constraint_key="max_estimated_rows",
                    stage=PolicyStage.POST_AST,
                    action=policy.actions.get("max_estimated_rows", PolicyAction.BLOCK),
                    message=(
                        f"MAX_ESTIMATED_ROWS_VIOLATION: 预估扫描 "
                        f"{explain_result.estimated_rows} 行，"
                        f"超过上限 {policy.max_estimated_rows} 行。"
                    ),
                )
            )

        highest = _pick_highest_action(violations)
        return PolicyEvaluationResult(
            passed=len(violations) == 0,
            action=highest,
            normalized_sql=normalized_sql,
            violations=violations,
            warnings=warnings,
            applied_rule_ids=list(policy.applied_rule_ids),
        )

    @staticmethod
    def _check_select_ast(
        stmt: exp.Select, policy: EffectivePolicy, violations: list[PolicyViolation]
    ) -> None:
        rule_tag = policy.applied_rule_ids[-1] if policy.applied_rule_ids else "policy"
        if policy.forbid_select_star and any(
            not isinstance(star.parent, exp.Count) for star in stmt.find_all(exp.Star)
        ):
            violations.append(
                PolicyViolation(
                    rule_id=rule_tag,
                    constraint_key="forbid_select_star",
                    stage=PolicyStage.POST_AST,
                    action=policy.actions.get("forbid_select_star", PolicyAction.FEEDBACK_RETRY),
                    message="FORBID_SELECT_STAR: 禁止使用 SELECT *，请显式列出所需字段。",
                )
            )

        if policy.forbid_cartesian_join and _has_cartesian_join(stmt):
            violations.append(
                PolicyViolation(
                    rule_id=rule_tag,
                    constraint_key="forbid_cartesian_join",
                    stage=PolicyStage.POST_AST,
                    action=policy.actions.get("forbid_cartesian_join", PolicyAction.BLOCK),
                    message="FORBID_CARTESIAN_JOIN: 禁止无 ON/USING 条件的笛卡尔积关联。",
                )
            )

        cte_names = {
            cte.alias_or_name.lower() for cte in stmt.find_all(exp.CTE) if cte.alias_or_name
        }
        table_refs = {
            ".".join(p for p in (t.catalog, t.db, t.name) if p).lower()
            for t in stmt.find_all(exp.Table)
            if t.name and t.name.lower() not in cte_names
        }
        if policy.max_join_tables is not None and len(table_refs) > policy.max_join_tables:
            violations.append(
                PolicyViolation(
                    rule_id=rule_tag,
                    constraint_key="max_join_tables",
                    stage=PolicyStage.POST_AST,
                    action=policy.actions.get("max_join_tables", PolicyAction.FEEDBACK_RETRY),
                    message=(
                        f"MAX_JOIN_TABLES_VIOLATION: 关联了 {len(table_refs)} 张表，"
                        f"超过上限 {policy.max_join_tables} 张。"
                    ),
                )
            )

        depth = _subquery_depth(stmt)
        if policy.max_subquery_depth is not None and depth > policy.max_subquery_depth:
            violations.append(
                PolicyViolation(
                    rule_id=rule_tag,
                    constraint_key="max_subquery_depth",
                    stage=PolicyStage.POST_AST,
                    action=policy.actions.get("max_subquery_depth", PolicyAction.FEEDBACK_RETRY),
                    message=(
                        f"MAX_SUBQUERY_DEPTH_VIOLATION: 子查询/CTE 嵌套深度 {depth}，"
                        f"超过上限 {policy.max_subquery_depth} 层。"
                    ),
                )
            )

        if policy.require_partition_filter and policy.partition_columns:
            where_node = stmt.args.get("where")
            part_cols = {c.lower() for c in policy.partition_columns}
            where_cols = (
                {col.name.lower() for col in where_node.find_all(exp.Column)}
                if where_node is not None
                else set()
            )
            if not (part_cols & where_cols):
                violations.append(
                    PolicyViolation(
                        rule_id=rule_tag,
                        constraint_key="require_partition_filter",
                        stage=PolicyStage.POST_AST,
                        action=policy.actions.get(
                            "require_partition_filter", PolicyAction.FEEDBACK_RETRY
                        ),
                        message=(
                            f"REQUIRE_PARTITION_FILTER: 必须在 WHERE 条件中包含分区列 "
                            f"{', '.join(policy.partition_columns)}。"
                        ),
                    )
                )

    @staticmethod
    def _apply_limit_policy(
        stmt: exp.Select,
        policy: EffectivePolicy,
        violations: list[PolicyViolation],
        warnings: list[str],
    ) -> exp.Select:
        limit_val = _extract_limit_value(stmt)
        if limit_val is None and policy.default_limit is not None:
            return stmt.limit(policy.default_limit)
        if (
            limit_val is not None
            and policy.max_limit is not None
            and limit_val > policy.max_limit
        ):
            action = policy.actions.get("max_limit", PolicyAction.AUTO_REWRITE)
            if action == PolicyAction.AUTO_REWRITE:
                warnings.append(
                    f"LIMIT 已按治理策略从 {limit_val} 自动裁剪至 {policy.max_limit}。"
                )
                return stmt.limit(policy.max_limit)
            violations.append(
                PolicyViolation(
                    rule_id=policy.applied_rule_ids[-1] if policy.applied_rule_ids else "policy",
                    constraint_key="max_limit",
                    stage=PolicyStage.POST_AST,
                    action=action,
                    message=f"MAX_LIMIT_VIOLATION: LIMIT {limit_val} 超过上限 {policy.max_limit}。",
                )
            )
        return stmt
