"""L1 Architecture Boundary & Security Guardrail Tests (enforced via Python AST).

Pushes architectural invariants down from prose docs into deterministic CI failures:
1. oda-agent must NEVER directly import oda_hub (must use HubClient protocol).
2. oda-core must NEVER import vendor/framework SDKs (FastAPI, LangGraph, concrete DB drivers).
3. FastAPI apps must NEVER register physical DELETE endpoints (No Physical Delete policy).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml
from oda_agent.model_router import BuiltinLangChainRouter
from oda_agent.prompt_loader import PromptLoader
from oda_core.models import IntentType

ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = ROOT / "packages"

FORBIDDEN_IN_CORE = {
    "fastapi",
    "langgraph",
    "langchain_openai",
    "oda_hub",
    "oda_agent",
    "oda_adapters",
    "clickhouse_connect",
    "trino",
    "pymysql",
}


def _iter_py_files(directory: Path) -> list[Path]:
    return sorted(directory.rglob("*.py"))


def _extract_top_level_imports(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module.split(".")[0])
    return imports


def test_oda_agent_never_imports_oda_hub() -> None:
    agent_src = PACKAGES_DIR / "oda-agent" / "src"
    for py_file in _iter_py_files(agent_src):
        imports = _extract_top_level_imports(py_file)
        assert "oda_hub" not in imports, (
            f"ARCHITECTURE_VIOLATION: {py_file.relative_to(ROOT)} directly imports oda_hub. "
            "Use HubClient protocol from oda_core.ports instead."
        )


def test_oda_core_remains_vendor_and_framework_neutral() -> None:
    core_src = PACKAGES_DIR / "oda-core" / "src"
    for py_file in _iter_py_files(core_src):
        imports = _extract_top_level_imports(py_file)
        bad = imports & FORBIDDEN_IN_CORE
        assert not bad, (
            f"ARCHITECTURE_VIOLATION: {py_file.relative_to(ROOT)} imports forbidden modules: {bad}"
        )


def test_no_physical_delete_routes_registered() -> None:
    hub_src = PACKAGES_DIR / "oda-hub" / "src"
    for py_file in _iter_py_files(hub_src):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "delete"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in {"app", "router"}
            ):
                raise AssertionError(
                    f"NO_DELETE_VIOLATION: Physical DELETE route found in "
                    f"{py_file.relative_to(ROOT)}:{node.lineno}. Use soft-disable/archive."
                )


def test_oda_agent_contains_no_hardcoded_data_pool_business_literals() -> None:
    """Domain-agnostic kernel invariant: oda-agent must never hardcode data_pool tables/enums."""
    pool_dir = ROOT / "data_pool"
    forbidden_tokens: set[str] = {"ods_raw"}

    mirrors = yaml.safe_load((pool_dir / "catalog_mirrors.yaml").read_text(encoding="utf-8")) or []
    for item in mirrors:
        urn = str(item.get("urn", ""))
        if "." in urn:
            forbidden_tokens.add(urn.split(".")[-1])

    overlays = (
        yaml.safe_load((pool_dir / "catalog_overlays.yaml").read_text(encoding="utf-8")) or []
    )
    for item in overlays:
        for values in (item.get("enum_dicts") or {}).values():
            for val in values:
                # Guard domain-specific enum values (e.g. region names) from leaking into kernel
                if any(ord(ch) > 127 for ch in str(val)):
                    forbidden_tokens.add(str(val))

    agent_src = PACKAGES_DIR / "oda-agent" / "src"
    for py_file in _iter_py_files(agent_src):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for tok in forbidden_tokens:
                    assert tok not in node.value, (
                        f"DOMAIN_LEAK_VIOLATION: Hardcoded data_pool token '{tok}' found in "
                        f"{py_file.relative_to(ROOT)}:{node.lineno}. Read dynamically from oda-hub."
                    )


def test_prompt_templates_exist_and_render_cleanly() -> None:
    """All LLM prompts must live in versioned `prompts/*.md` templates and render cleanly."""
    loader = PromptLoader()
    rendered_enhance = loader.render("query_enhance", history="Turn 1: Q=DAU", raw_query="North?")
    assert "Turn 1: Q=DAU" in rendered_enhance
    rendered_sql = loader.render(
        "sql_generate",
        dialect="clickhouse",
        dialect_hints="Use MergeTree",
        tables_desc="- t1",
        metrics_desc="- m1",
        lineage_desc="\nRecalled lineage & jobs:\n- src.t0 -> dw.t1 [type=batch_etl, job=job_1]\n",
        skill_context="",
        canonical_query="total",
        fix_section="",
    )
    assert "clickhouse" in rendered_sql
    assert "src.t0 -> dw.t1" in rendered_sql
    assert "job_1" in rendered_sql
    rendered_ans = loader.render(
        "answer_synthesize",
        raw_query="DAU?",
        draft_sql="SELECT 1",
        row_count=1,
        preview_rows=[{"a": 1}],
    )
    assert "SELECT 1" in rendered_ans
    rendered_intent = loader.render("intent_classify", raw_query="有哪些指标")
    assert "meta_qa" in rendered_intent
    assert "chitchat" in rendered_intent


def test_model_router_resolves_per_tier_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """BuiltinLangChainRouter resolves tier_fast / tier_sql / tier_reasoning independently."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("ODA_TIER_FAST_MODEL", "gemini-fast-custom")
    monkeypatch.setenv("ODA_TIER_SQL_MODEL", "gemini-sql-custom")
    monkeypatch.delenv("ODA_TIER_REASONING_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    router = BuiltinLangChainRouter()
    assert router.resolve_config(provider="gemini", tier="tier_fast").model_name == (
        "gemini-fast-custom"
    )
    assert router.resolve_config(provider="gemini", tier="tier_sql").model_name == (
        "gemini-sql-custom"
    )
    assert router.resolve_config(provider="gemini", tier="tier_reasoning").model_name == (
        "gemini-3.5-flash-lite"
    )


def test_all_active_intent_types_are_wired_in_graph() -> None:
    """Every active IntentType enum must be referenced and routable in oda-agent graph.py."""
    planned_v03_intents = {IntentType.ANOMALY_DIAGNOSIS}
    graph_src = (
        PACKAGES_DIR / "oda-agent" / "src" / "oda_agent" / "graph.py"
    ).read_text(encoding="utf-8")
    for intent in IntentType:
        if intent in planned_v03_intents:
            continue
        assert f"IntentType.{intent.name}" in graph_src, (
            f"UNWIRED_INTENT: IntentType.{intent.name} is declared in oda-core "
            "but never routed in oda-agent/graph.py."
        )
