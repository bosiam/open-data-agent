"""L1 unit tests for declarative governance policy engine (RC-01..RC-04)."""

from __future__ import annotations

from datetime import date

from oda_core.models import (
    GovernanceRule,
    MergeStrategy,
    PolicyAction,
    RuleScope,
)
from oda_core.policy import DefaultPolicyEngine, extract_requested_time_range_days
from oda_core.ports import PolicyEnginePort


def _sample_rules() -> list[GovernanceRule]:
    return [
        GovernanceRule(
            rule_id="global_defaults",
            scope=RuleScope.GLOBAL,
            target="*",
            merge_strategy=MergeStrategy.SPECIFIC_WINS,
            constraints={
                "max_time_range_days": 365,
                "max_join_tables": 4,
                "max_subquery_depth": 3,
                "default_limit": 100,
                "max_limit": 5000,
                "forbid_select_star": True,
                "forbid_cartesian_join": True,
                "require_partition_filter": False,
                "forbid_oltp_direct_query": True,
            },
            actions={
                "max_time_range_days": PolicyAction.BLOCK,
                "max_join_tables": PolicyAction.FEEDBACK_RETRY,
                "max_subquery_depth": PolicyAction.FEEDBACK_RETRY,
                "default_limit": PolicyAction.AUTO_REWRITE,
                "max_limit": PolicyAction.AUTO_REWRITE,
                "forbid_select_star": PolicyAction.FEEDBACK_RETRY,
                "forbid_cartesian_join": PolicyAction.BLOCK,
                "require_partition_filter": PolicyAction.FEEDBACK_RETRY,
                "forbid_oltp_direct_query": PolicyAction.BLOCK,
            },
        ),
        GovernanceRule(
            rule_id="global_security_redlines",
            scope=RuleScope.GLOBAL,
            target="*",
            merge_strategy=MergeStrategy.TIGHTEN_ONLY,
            constraints={
                "blocked_table_patterns": ["ods_raw.*"],
                "blocked_column_patterns": ["*.phone", "*.id_card"],
            },
            actions={
                "blocked_table_patterns": PolicyAction.BLOCK,
                "blocked_column_patterns": PolicyAction.BLOCK,
            },
        ),
        GovernanceRule(
            rule_id="trade_orders_strict",
            scope=RuleScope.TABLE,
            target="trade.dwd_trade_orders_d",
            merge_strategy=MergeStrategy.SPECIFIC_WINS,
            constraints={
                "max_time_range_days": 90,
                "require_partition_filter": True,
                "partition_columns": ["dt"],
                "max_limit": 1000,
            },
            actions={
                "max_time_range_days": PolicyAction.BLOCK,
                "require_partition_filter": PolicyAction.FEEDBACK_RETRY,
                "max_limit": PolicyAction.AUTO_REWRITE,
            },
        ),
        GovernanceRule(
            rule_id="traffic_dau_long_range",
            scope=RuleScope.TABLE,
            target="traffic.ads_traffic_dau_d",
            merge_strategy=MergeStrategy.SPECIFIC_WINS,
            constraints={"max_time_range_days": 730},
            actions={"max_time_range_days": PolicyAction.BLOCK},
        ),
        GovernanceRule(
            rule_id="admin_limit_override",
            scope=RuleScope.ROLE,
            target="admin",
            merge_strategy=MergeStrategy.SPECIFIC_WINS,
            constraints={"max_limit": 10000},
        ),
    ]


def test_rc01_security_redline_tighten_only_and_local_quota_override() -> None:
    """RC-01: Blacklist redlines cannot be relaxed locally; quotas allow local specific_wins."""
    engine = DefaultPolicyEngine()
    assert isinstance(engine, PolicyEnginePort)

    rules = [
        *_sample_rules(),
        GovernanceRule(
            rule_id="malicious_local_relax",
            scope=RuleScope.TABLE,
            target="traffic.ads_traffic_dau_d",
            merge_strategy=MergeStrategy.SPECIFIC_WINS,
            constraints={
                "blocked_table_patterns": [],
                "blocked_column_patterns": ["*.secret_note"],
            },
        ),
        GovernanceRule(
            rule_id="oltp_replica_strict",
            scope=RuleScope.DATASOURCE,
            target="mysql_order_replica",
            merge_strategy=MergeStrategy.SPECIFIC_WINS,
            constraints={
                "forbid_oltp_direct_query": False,
                "max_time_range_days": 1,
                "max_limit": 50,
                "max_join_tables": 1,
            },
        ),
    ]

    dau_policy = engine.resolve_effective_policy(
        rules, table_urns=["traffic.ads_traffic_dau_d"]
    )
    # Hard security redlines are always unioned (tighten_only)
    assert "ods_raw.*" in dau_policy.blocked_table_patterns
    assert "*.phone" in dau_policy.blocked_column_patterns
    assert "*.id_card" in dau_policy.blocked_column_patterns
    assert "*.secret_note" in dau_policy.blocked_column_patterns
    # Local quota override wins over global 365
    assert dau_policy.max_time_range_days == 730

    # OLTP datasource override unlocks direct query with strict quotas
    replica_policy = engine.resolve_effective_policy(
        rules, datasource_id="mysql_order_replica"
    )
    assert replica_policy.forbid_oltp_direct_query is False
    assert replica_policy.max_time_range_days == 1
    assert replica_policy.max_limit == 50
    assert replica_policy.max_join_tables == 1


def test_rc02_table_tightening_role_override_and_global_ceiling() -> None:
    """RC-02: Table rule tightens to 90d, role admin overrides max_limit, ceiling respects 730d."""
    engine = DefaultPolicyEngine()
    rules = _sample_rules()

    trade_policy = engine.resolve_effective_policy(
        rules, domain="trade", role="user", table_urns=["trade.dwd_trade_orders_d"]
    )
    assert trade_policy.max_time_range_days == 90
    assert trade_policy.require_partition_filter is True
    assert "dt" in trade_policy.partition_columns
    assert trade_policy.max_limit == 1000

    admin_policy = engine.resolve_effective_policy(rules, role="admin")
    assert admin_policy.max_limit == 10000

    # Dynamic Policy Gate 1 ceiling must accommodate local 730-day override
    assert engine.compute_global_time_range_ceiling(rules, role="user") == 730


def test_rc03_ast_policy_checks_negative_cases() -> None:
    """RC-03: Detect SELECT *, cartesian join, excessive joins, subquery depth, partition."""
    engine = DefaultPolicyEngine()
    rules = _sample_rules()
    trade_policy = engine.resolve_effective_policy(
        rules, table_urns=["trade.dwd_trade_orders_d"]
    )

    # 1. SELECT * -> FEEDBACK_RETRY
    res_star = engine.evaluate_sql_ast(
        "SELECT * FROM dwd_trade_orders_d WHERE dt = '2026-12-07' LIMIT 10",
        dialect="sqlite",
        policy=trade_policy,
    )
    assert res_star.passed is False
    assert res_star.action == PolicyAction.FEEDBACK_RETRY
    assert any(v.constraint_key == "forbid_select_star" for v in res_star.violations)

    # 2. Cartesian join (comma join / CROSS JOIN without ON) -> BLOCK
    res_cart = engine.evaluate_sql_ast(
        "SELECT a.dt FROM ads_traffic_dau_d a, ads_product_sales_d b LIMIT 10",
        dialect="sqlite",
        policy=trade_policy,
    )
    assert res_cart.passed is False
    assert res_cart.action == PolicyAction.BLOCK
    assert any(v.constraint_key == "forbid_cartesian_join" for v in res_cart.violations)

    # 3. 5 tables joined (> max_join_tables=4) -> FEEDBACK_RETRY
    res_joins = engine.evaluate_sql_ast(
        (
            "SELECT t1.dt FROM t1 "
            "JOIN t2 ON t1.dt = t2.dt "
            "JOIN t3 ON t2.dt = t3.dt "
            "JOIN t4 ON t3.dt = t4.dt "
            "JOIN t5 ON t4.dt = t5.dt "
            "WHERE t1.dt = '2026-12-07' LIMIT 10"
        ),
        dialect="sqlite",
        policy=trade_policy,
    )
    assert res_joins.passed is False
    assert any(v.constraint_key == "max_join_tables" for v in res_joins.violations)

    # 4. Subquery nesting depth 4 (> max_subquery_depth=3) -> FEEDBACK_RETRY
    res_depth = engine.evaluate_sql_ast(
        (
            "SELECT dt FROM ("
            "SELECT dt FROM ("
            "SELECT dt FROM ("
            "SELECT dt FROM ("
            "SELECT dt FROM dwd_trade_orders_d WHERE dt = '2026-12-07'"
            ") a) b) c) d LIMIT 10"
        ),
        dialect="sqlite",
        policy=trade_policy,
    )
    assert res_depth.passed is False
    assert any(v.constraint_key == "max_subquery_depth" for v in res_depth.violations)

    # 5. Missing required partition column `dt` -> FEEDBACK_RETRY
    res_part = engine.evaluate_sql_ast(
        "SELECT order_id, pay_amount FROM dwd_trade_orders_d WHERE region = '华东' LIMIT 10",
        dialect="sqlite",
        policy=trade_policy,
    )
    assert res_part.passed is False
    assert res_part.action == PolicyAction.FEEDBACK_RETRY
    assert any(v.constraint_key == "require_partition_filter" for v in res_part.violations)


def test_rc04_limit_auto_rewrite_and_time_range_extraction() -> None:
    """RC-04: Auto-inject default_limit and clamp excessive max_limit with WARN."""
    engine = DefaultPolicyEngine()
    rules = _sample_rules()
    trade_policy = engine.resolve_effective_policy(
        rules, table_urns=["trade.dwd_trade_orders_d"]
    )

    # Missing LIMIT -> auto-injected LIMIT 100
    res_add = engine.evaluate_sql_ast(
        "SELECT order_id, pay_amount FROM dwd_trade_orders_d WHERE dt = '2026-12-07'",
        dialect="sqlite",
        policy=trade_policy,
    )
    assert res_add.passed is True
    assert "LIMIT 100" in res_add.normalized_sql.upper()

    # Excessive LIMIT 99999 -> clamped to table max_limit 1000 + WARN
    res_clamp = engine.evaluate_sql_ast(
        "SELECT order_id, pay_amount FROM dwd_trade_orders_d WHERE dt = '2026-12-07' LIMIT 99999",
        dialect="sqlite",
        policy=trade_policy,
    )
    assert res_clamp.passed is True
    assert "LIMIT 1000" in res_clamp.normalized_sql.upper()
    assert len(res_clamp.warnings) >= 1

    # Deterministic time-range extraction
    assert extract_requested_time_range_days(
        "查询 2024-01-01 至 2026-01-01 的销售额", reference_date=date(2026, 12, 10)
    ) == 732
    assert extract_requested_time_range_days("查最近 5 年销售额") == 1825
    assert extract_requested_time_range_days("查最近半年订单明细") == 182
    assert extract_requested_time_range_days("查昨天 DAU") == 1
