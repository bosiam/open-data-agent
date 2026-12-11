"""Automated code-to-doc consistency gate for state-machine Mermaid diagrams.

Ensures high-frequency state machines (LangGraph StateGraph, staged approval loop,
and Task/Release lifecycles) stay rendered in declarative Mermaid and remain 100%
synchronized with the actual compiled graph nodes, edges, and core status enums.
"""

from __future__ import annotations

import re
from pathlib import Path

from oda_adapters.local_adapters import SqliteQueryAdapter
from oda_adapters.mock_adapters import MockBIAdapter
from oda_agent.graph import OpenDataAgentGraph
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_core.models import ReleaseStatus
from oda_hub.in_process_client import InProcessHubClient
from oda_hub.yaml_repository import YamlFileHubRepository

REPO_ROOT = Path(__file__).resolve().parents[2]
_MERMAID_BLOCK_RE = re.compile(r"```mermaid\s*\n(.*?)```", re.DOTALL)
_EDGE_RE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:-->|-\.->)(?:\|[^|]*\|)?\s*([A-Za-z_][A-Za-z0-9_]*)"
)


def _extract_mermaid_blocks(md_path: Path) -> list[str]:
    text = md_path.read_text(encoding="utf-8")
    return _MERMAID_BLOCK_RE.findall(text)


def _parse_mermaid_graph(block: str) -> tuple[set[str], set[tuple[str, str]]]:
    nodes: set[str] = set()
    edges: set[tuple[str, str]] = set()
    for raw_line in block.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(
            ("%%", "flowchart", "graph", "subgraph", "end", "classDef", "class ", "style ")
        ):
            continue
        m = _EDGE_RE.match(line)
        if m:
            src, dst = m.group(1), m.group(2)
            nodes.add(src)
            nodes.add(dst)
            edges.add((src, dst))
    return nodes, edges


def _compiled_stategraph_topology(tmp_path: Path) -> tuple[set[str], set[tuple[str, str]]]:
    client = InProcessHubClient(YamlFileHubRepository(REPO_ROOT / "data_pool"))
    agent = OpenDataAgentGraph(
        hub_client=client,
        query_port=SqliteQueryAdapter(tmp_path / "w.db"),
        bi_port=MockBIAdapter(),
        runtime_store=SqliteRuntimeStore(tmp_path / "r.db"),
        checkpointer=SqliteCheckpointSaver(tmp_path / "r.db"),
    )
    compiled = agent.graph.get_graph()
    real_nodes = {n for n in compiled.nodes if n not in ("__start__", "__end__")}
    real_edges = {
        (e.source, e.target)
        for e in compiled.edges
        if e.source not in ("__start__", "__end__") and e.target not in ("__start__", "__end__")
    }
    return real_nodes, real_edges


def test_docs_03_mermaid_matches_compiled_stategraph_nodes_and_edges(tmp_path: Path) -> None:
    """docs/03 Mermaid diagram must cover 100% of compiled LangGraph nodes and edges."""
    real_nodes, real_edges = _compiled_stategraph_topology(tmp_path)
    doc_03 = REPO_ROOT / "docs" / "03-agent-orchestration-and-sql.md"
    content = doc_03.read_text(encoding="utf-8")

    assert "stategraph-flow.svg" not in content
    assert "staged-pipeline-loop.svg" not in content

    blocks = _extract_mermaid_blocks(doc_03)
    assert len(blocks) >= 2, "docs/03 must contain Mermaid blocks for StateGraph and staged loop"

    doc_nodes, doc_edges = _parse_mermaid_graph(blocks[0])
    # Exclude START/END pseudonodes if present
    doc_real_nodes = doc_nodes - {"START", "END"}
    assert doc_real_nodes == real_nodes, (
        f"StateGraph doc drift! Missing in docs/03: {real_nodes - doc_real_nodes}; "
        f"Extra in docs/03: {doc_real_nodes - real_nodes}"
    )
    missing_edges = real_edges - doc_edges
    assert not missing_edges, (
        f"Missing StateGraph edges in docs/03 Mermaid: {sorted(missing_edges)}"
    )


def test_readmes_use_mermaid_and_cover_all_stategraph_nodes(tmp_path: Path) -> None:
    """Both README.md and README_en.md must use Mermaid covering all real StateGraph nodes."""
    real_nodes, real_edges = _compiled_stategraph_topology(tmp_path)
    for filename in ("README.md", "README_en.md"):
        path = REPO_ROOT / filename
        content = path.read_text(encoding="utf-8")
        assert "stategraph-flow.svg" not in content, f"{filename} still references stale SVG"
        blocks = _extract_mermaid_blocks(path)
        assert blocks, f"{filename} must embed a Mermaid StateGraph diagram"
        doc_nodes, doc_edges = _parse_mermaid_graph(blocks[0])
        assert (doc_nodes - {"START", "END"}) == real_nodes, f"Node drift in {filename}"
        missing = real_edges - doc_edges
        assert not missing, f"Missing edges in {filename}: {sorted(missing)}"


def test_docs_04_and_05_state_machines_use_mermaid_and_match_enums() -> None:
    """docs/04 approval sequence and docs/05 lifecycle state machine must use Mermaid."""
    doc_04 = REPO_ROOT / "docs" / "04-governance-and-memory.md"
    c04 = doc_04.read_text(encoding="utf-8")
    assert "approval-sequence.svg" not in c04
    b04 = _extract_mermaid_blocks(doc_04)
    assert any("sequenceDiagram" in b for b in b04), "docs/04 must include Mermaid sequenceDiagram"

    doc_05 = REPO_ROOT / "docs" / "05-spi-data-model-and-deploy.md"
    c05 = doc_05.read_text(encoding="utf-8")
    assert "task-state-machine.svg" not in c05
    b05 = _extract_mermaid_blocks(doc_05)
    state_blocks = [b for b in b05 if "stateDiagram" in b]
    assert state_blocks, "docs/05 must include Mermaid stateDiagram-v2"
    combined_state = "\n".join(state_blocks).lower()
    for status in ReleaseStatus:
        assert status.value in combined_state, f"Missing ReleaseStatus.{status.name} in docs/05"
    for task_status in ("in_progress", "awaiting_input", "completed", "rejected", "failed"):
        assert task_status in combined_state, f"Missing task status {task_status} in docs/05"
