"""L1 Architecture Boundary & Security Guardrail Tests (enforced via Python AST).

Pushes architectural invariants down from prose docs into deterministic CI failures:
1. oda-agent must NEVER directly import oda_hub (must use HubClient protocol).
2. oda-core must NEVER import vendor/framework SDKs (FastAPI, LangGraph, concrete DB drivers).
3. FastAPI apps must NEVER register physical DELETE endpoints (No Physical Delete policy).
"""

from __future__ import annotations

import ast
from pathlib import Path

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
