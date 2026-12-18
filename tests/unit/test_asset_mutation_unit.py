"""L1 unit & AST boundary tests for v0.2 asset mutation & regex retirement (AM-01..AM-05)."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from oda_agent.graph import OpenDataAgentGraph
from oda_agent.prompt_loader import PromptLoader
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_core.models import IntentClassification, IntentType
from oda_hub.in_process_client import InProcessHubClient
from oda_hub.yaml_repository import YamlFileHubRepository

REPO_ROOT = Path(__file__).resolve().parents[2]

# Exact allowlist of permitted re.compile variables across all packages/* (A10 + B9, zero C-class)
ALLOWED_REGEX_VARS: frozenset[str] = frozenset(
    {
        # A. Security, tokenizers, ISO format, explicit key:value
        "_PLAINTEXT_PWD_RE",
        "_SECRET_PATTERN",
        "_ASCII_WORD_RE",
        "_CJK_RUN_RE",
        "_ISO_DATE_RE",
        "_IP_RE",
        "_PORT_RE",
        "_TABLE_RE",
        # B. Isolated 0-token offline fallbacks only
        "_SQL_ONLY_RE",
        "_INLINE_CHART_RE",
        "_BI_DASHBOARD_RE",
        "_CHITCHAT_RE",
        "_META_QA_RE",
        "_META_QA_EXCLUDE_RE",
        "_GT_NUM_RE",
        "_LT_NUM_RE",
        "_REL_SPAN_RE",
    }
)

RETIRED_REGEX_VARS: frozenset[str] = frozenset(
    {
        "_UNREGISTERED_RATE_RE",
        "_EXPLICIT_DIALECT_RE",
        "_AMBIGUOUS_COHORT_RE",
        "_DESTRUCTIVE_RE",
        "_SENSITIVE_COL_RE",
    }
)


class _StaticReplyModel:
    def __init__(self, content: str) -> None:
        self._content = content

    def invoke(self, _messages: list[Any]) -> Any:
        text = self._content

        class _R:
            content = text

        return _R()


def test_am01_intent_classification_contract_and_prompt_templates(tmp_path: Path) -> None:
    """AM-01: IntentType + IntentClassification + bilingual templates render cleanly."""
    assert IntentType.METRIC_CREATE.value == "metric_create"
    assert IntentType.TABLE_CREATE.value == "table_create"

    ic = IntentClassification(
        intent="table_create",
        target_dialect="clickhouse",
        needs_clarification=True,
        clarification_question="请提供字段定义",
    )
    assert ic.target_dialect == "clickhouse"
    assert ic.needs_clarification is True

    for lang in ("en", "zh"):
        loader = PromptLoader(lang=lang)
        assert "metric_create" in loader.render("intent_classify", raw_query="新增指标客单价")
        assert "table_create" in loader.render("intent_classify", raw_query="建表 ads_x")
        assert "expression_sql" in loader.render(
            "metric_draft",
            tables_desc="- dwd_trade_orders_d: order_id, pay_amount",
            existing_metrics="- dau",
            canonical_query="新增指标客单价 SUM(pay_amount)/COUNT(order_id)",
            feedback="",
        )
        assert "CREATE TABLE" in loader.render(
            "ddl_generate",
            dialect="clickhouse",
            dialect_hints="Use MergeTree",
            tables_desc="- dwd_trade_orders_d",
            canonical_query="建表 ads_user_retention_d (dt String, user_id String)",
            feedback="",
        )

    # Verify intake populates target_dialect, needs_clarification, clarification_question in state
    from oda_adapters.local_adapters import SqliteQueryAdapter
    from oda_adapters.mock_adapters import MockBIAdapter

    client = InProcessHubClient(YamlFileHubRepository(REPO_ROOT / "data_pool"))
    fake_fast = _StaticReplyModel(
        '{"intent": "metric_create", "sql_only": false, "inline_chart": false, '
        '"chart_type": "bar", "target_dialect": "clickhouse", '
        '"needs_clarification": true, "clarification_question": "请补充客单价的计算公式"}'
    )
    graph = OpenDataAgentGraph(
        hub_client=client,
        query_port=SqliteQueryAdapter(tmp_path / "w.db"),
        bi_port=MockBIAdapter(),
        runtime_store=SqliteRuntimeStore(tmp_path / "r.db"),
        checkpointer=SqliteCheckpointSaver(tmp_path / "r.db"),
        tier_models={"tier_fast": fake_fast},
    )
    intake_out = graph._node_intake(
        {"session_id": "s1", "user_id": "u1", "raw_query": "帮我新增指标客单价"}
    )
    assert intake_out["intent"] == "metric_create"
    assert intake_out["target_dialect"] == "clickhouse"
    assert intake_out["needs_clarification"] is True
    assert intake_out["clarification_question"] == "请补充客单价的计算公式"


def test_am05_ast_regex_allowlist_across_all_packages() -> None:
    """AM-05: Every re.compile across packages/* must be in ALLOWED_REGEX_VARS; no inline re."""
    packages_dir = REPO_ROOT / "packages"
    violations: list[str] = []

    for py_file in sorted(packages_dir.rglob("*.py")):
        rel = py_file.relative_to(REPO_ROOT).as_posix()
        source = py_file.read_text(encoding="utf-8")
        if "SELECT phone FROM" in source and "DROP TABLE" in source:
            violations.append(f"{rel}: contains fabricated fake SQL short-circuit")
        tree = ast.parse(source, filename=rel)

        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                val = node.value
                if (
                    isinstance(val, ast.Call)
                    and isinstance(val.func, ast.Attribute)
                    and isinstance(val.func.value, ast.Name)
                    and val.func.value.id == "re"
                    and val.func.attr == "compile"
                ):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for target in targets:
                        if isinstance(target, ast.Name):
                            if target.id in RETIRED_REGEX_VARS:
                                violations.append(f"{rel}:{node.lineno} retired regex {target.id}")
                            elif target.id not in ALLOWED_REGEX_VARS:
                                violations.append(
                                    f"{rel}:{node.lineno} unapproved re.compile {target.id}"
                                )
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "re"
                and node.func.attr in ("search", "findall", "match")
            ):
                violations.append(
                    f"{rel}:{node.lineno} inline re.{node.func.attr}() forbidden (use allowlist)"
                )

    assert not violations, "Regex governance violations:\n" + "\n".join(violations)


def test_am04_guardrails_three_channel_isolation_skips_empty_draft_sql(tmp_path: Path) -> None:
    """AM-04: Bundled mode with empty draft_sql skips Channel 1 (no EMPTY_SQL) and checks Ch 3."""
    from oda_adapters.local_adapters import SqliteQueryAdapter
    from oda_adapters.mock_adapters import MockBIAdapter

    client = InProcessHubClient(YamlFileHubRepository(REPO_ROOT / "data_pool"))
    graph = OpenDataAgentGraph(
        hub_client=client,
        query_port=SqliteQueryAdapter(tmp_path / "w.db"),
        bi_port=MockBIAdapter(),
        runtime_store=SqliteRuntimeStore(tmp_path / "r.db"),
        checkpointer=SqliteCheckpointSaver(tmp_path / "r.db"),
    )
    out = graph._node_guardrails(
        {
            "session_id": "s_am04",
            "user_id": "u1",
            "approval_mode": "bundled",
            "intent": "metric_create",
            "sop_path": "PATH_C",
            "draft_sql": "",
            "draft_ddl": "",
            "draft_metric_spec": {
                "metric_id": "aov",
                "name": "客单价",
                "expression_sql": "SUM(pay_amount) / COUNT(order_id)",
                "filter_sql": "is_test = 0",
            },
        }
    )
    assert "blocked_reason" not in out
    assert out.get("draft_sql") == ""


def test_am02_positive_statement_allowlist_and_semantic_error_codes() -> None:
    """AM-02: SELECT / CREATE_TABLE / EXPRESSION positive allowlist + semantic violation codes."""
    from oda_core.models import AllowedStatement
    from oda_core.security import SqlglotValidator

    v = SqlglotValidator()
    sel = frozenset({AllowedStatement.SELECT})
    ct = frozenset({AllowedStatement.CREATE_TABLE})
    expr = frozenset({AllowedStatement.EXPRESSION})

    # SELECT allowlist: accepts Select / WITH / UNION / Subquery
    assert v.validate_safe("SELECT 1", "sqlite", allowed_statements=sel).is_valid
    assert v.validate_safe(
        "WITH c AS (SELECT 1) SELECT * FROM c", "sqlite", allowed_statements=sel
    ).is_valid
    assert v.validate_safe("SELECT 1 UNION ALL SELECT 2", "sqlite", allowed_statements=sel).is_valid
    assert v.validate_safe("(SELECT 1)", "sqlite", allowed_statements=sel).is_valid

    # SELECT allowlist: rejects ALTER ADD / RENAME / OPTIMIZE / VALUES / EXPLAIN / DROP / UPDATE
    for bad_sql, expected_code in (
        ("ALTER TABLE t ADD COLUMN x INT", "STATEMENT_NOT_ALLOWED"),
        ("RENAME TABLE a TO b", "STATEMENT_NOT_ALLOWED"),
        ("OPTIMIZE TABLE a", "STATEMENT_NOT_ALLOWED"),
        ("VALUES (1, 2)", "STATEMENT_NOT_ALLOWED"),
        ("EXPLAIN SELECT 1", "STATEMENT_NOT_ALLOWED"),
        ("DROP TABLE t", "NO_DELETE_VIOLATION"),
        ("DELETE FROM t WHERE id = 1", "NO_DELETE_VIOLATION"),
        ("UPDATE t SET x = 1", "READONLY_VIOLATION"),
        ("INSERT INTO t VALUES (1)", "READONLY_VIOLATION"),
    ):
        res = v.validate_safe(bad_sql, "clickhouse", allowed_statements=sel)
        assert not res.is_valid, f"Expected rejection for: {bad_sql}"
        assert any(expected_code in msg for msg in res.violations), (
            f"Expected {expected_code} for {bad_sql}, got {res.violations}"
        )

    # CREATE_TABLE allowlist: accepts ONLY single explicit-column CREATE TABLE
    ok_ddl = "CREATE TABLE ads_ret (dt String, uid String) ENGINE = MergeTree() ORDER BY (dt)"
    assert v.validate_safe(ok_ddl, "clickhouse", allowed_statements=ct, default_limit=None).is_valid

    for bad_ddl, expected_code in (
        ("CREATE TABLE ads_ret AS SELECT 1 AS a", "STATEMENT_NOT_ALLOWED"),
        ("CREATE VIEW v_ret AS SELECT 1", "STATEMENT_NOT_ALLOWED"),
        ("ALTER TABLE t ADD COLUMN x String", "STATEMENT_NOT_ALLOWED"),
        ("UPDATE t SET x = 1", "READONLY_VIOLATION"),
        ("CREATE TABLE a (id Int32); CREATE TABLE b (id Int32)", "MULTI_STATEMENT_FORBIDDEN"),
    ):
        res = v.validate_safe(bad_ddl, "clickhouse", allowed_statements=ct, default_limit=None)
        assert not res.is_valid, f"Expected rejection for: {bad_ddl}"
        assert any(expected_code in msg for msg in res.violations), (
            f"Expected {expected_code} for {bad_ddl}, got {res.violations}"
        )

    # EXPRESSION allowlist: accepts formulas & filters, rejects DROP / UPDATE
    assert v.validate_safe(
        "SUM(pay_amount)/COUNT(order_id)",
        "clickhouse",
        allowed_statements=expr,
        default_limit=None,
    ).is_valid
    assert v.validate_safe(
        "is_test = 0 AND status != 'cancelled'",
        "sqlite",
        allowed_statements=expr,
        default_limit=None,
    ).is_valid
    res_bad_expr = v.validate_safe(
        "DROP TABLE t", "sqlite", allowed_statements=expr, default_limit=None
    )
    assert not res_bad_expr.is_valid
    assert any("NO_DELETE_VIOLATION" in msg for msg in res_bad_expr.violations)


def test_am03_create_table_columndef_blacklist_from_governance_rules() -> None:
    """AM-03: ColumnDef sensitive column declared ONLY in governance_rules.yaml is blocked."""
    from oda_core.models import AllowedStatement
    from oda_core.security import SqlglotValidator

    repo = YamlFileHubRepository(REPO_ROOT / "data_pool")
    rules = repo.list_blacklists(active_only=True)
    v = SqlglotValidator()
    ddl = (
        "CREATE TABLE ads_user_ret (dt String, phone String) "
        "ENGINE = MergeTree() ORDER BY (dt)"
    )
    res = v.validate_safe(
        ddl,
        dialect="clickhouse",
        blacklists=rules,
        allowed_statements=frozenset({AllowedStatement.CREATE_TABLE}),
        default_limit=None,
    )
    assert not res.is_valid
    assert any("SENSITIVE_COLUMN_VIOLATION" in msg for msg in res.violations)
