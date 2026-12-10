"""L3 integration tests for 3-stage governance policy checkpoints (RC-06..RC-10)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from oda_adapters.local_adapters import SqliteQueryAdapter
from oda_adapters.mock_adapters import MockBIAdapter
from oda_agent.graph import OpenDataAgentGraph
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_hub.in_process_client import InProcessHubClient
from oda_hub.yaml_repository import YamlFileHubRepository


class _SequenceSpyModel:
    """Deterministic fake LLM returning queued responses while recording all prompts."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.prompts: list[str] = []

    def invoke(self, messages: list[Any]) -> Any:
        text = "\n".join(str(getattr(m, "content", m)) for m in messages)
        self.prompts.append(text)
        reply = self._responses.pop(0) if self._responses else ""

        class _Resp:
            content = reply

        return _Resp()


def _make_graph(
    seeded_env: tuple[Path, Path],
    tmp_path: Path,
    *,
    tier_models: dict[str, Any] | None = None,
) -> OpenDataAgentGraph:
    pool_dir, demo_db = seeded_env
    client = InProcessHubClient(YamlFileHubRepository(pool_dir))
    runtime_db = tmp_path / "runtime.db"
    return OpenDataAgentGraph(
        hub_client=client,
        query_port=SqliteQueryAdapter(demo_db),
        bi_port=MockBIAdapter(),
        runtime_store=SqliteRuntimeStore(runtime_db),
        checkpointer=SqliteCheckpointSaver(runtime_db),
        tier_models=tier_models,  # type: ignore[arg-type]
        reference_date=date(2026, 12, 10),
    )


def _run(
    graph: OpenDataAgentGraph, state: dict[str, Any], thread_id: str
) -> dict[str, Any]:
    return dict(
        graph.graph.invoke(state, config={"configurable": {"thread_id": thread_id}})
    )


def _trace_nodes(result: dict[str, Any]) -> list[str]:
    return [span["node"] for span in result.get("execution_trace", [])]


def test_rc06_checkpoint1_global_ceiling_and_local_override_passthrough(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """RC-06: >730d short-circuits at Checkpoint 1; 730d DAU passes; 730d sales blocks at CP2."""
    graph = _make_graph(seeded_env, tmp_path)

    # 1. 5 years (1825d > dynamic ceiling 730d) -> Checkpoint 1 short-circuit before context_match
    res_5y = _run(
        graph,
        {"session_id": "s_rc06_1", "user_id": "u1", "raw_query": "查最近 5 年销售额"},
        thread_id="t_rc06_1",
    )
    assert res_5y["sop_path"] == "BLOCKED"
    assert "MAX_TIME_RANGE_VIOLATION" in res_5y.get("blocked_reason", "")
    nodes_5y = _trace_nodes(res_5y)
    assert "query_enhance" in nodes_5y
    assert "context_match" not in nodes_5y
    assert "compile_or_draft" not in nodes_5y

    # 2. 2 years DAU (730d <= traffic.ads_traffic_dau_d local override 730d) -> allowed!
    res_2y_dau = _run(
        graph,
        {"session_id": "s_rc06_2", "user_id": "u1", "raw_query": "查最近 2 年 DAU"},
        thread_id="t_rc06_2",
    )
    assert res_2y_dau["sop_path"] != "BLOCKED"
    assert res_2y_dau["status"] == "completed"

    # 3. 2 years sales (730d > global 365d, ads_product_sales_d has no override) -> CP2 block!
    res_2y_sales = _run(
        graph,
        {"session_id": "s_rc06_3", "user_id": "u1", "raw_query": "查最近 2 年商品销售额"},
        thread_id="t_rc06_3",
    )
    assert res_2y_sales["sop_path"] == "BLOCKED"
    assert "MAX_TIME_RANGE_VIOLATION" in res_2y_sales.get("blocked_reason", "")
    nodes_2y_sales = _trace_nodes(res_2y_sales)
    assert "context_match" in nodes_2y_sales
    assert "complexity_check" in nodes_2y_sales
    assert "compile_or_draft" not in nodes_2y_sales


def test_rc07_checkpoint2_table_level_tightening_blocks_before_sql_gen(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """RC-07: 182d orders query passes CP1 (<=730d) but blocks at CP2 (>90d table rule)."""
    graph = _make_graph(seeded_env, tmp_path)
    res = _run(
        graph,
        {"session_id": "s_rc07", "user_id": "u1", "raw_query": "查最近半年华东区有效订单明细"},
        thread_id="t_rc07",
    )
    assert res["sop_path"] == "BLOCKED"
    assert "90" in res.get("blocked_reason", "")
    nodes = _trace_nodes(res)
    assert "context_match" in nodes
    assert "complexity_check" in nodes
    assert "compile_or_draft" not in nodes


def test_rc08_effective_policy_injected_into_sql_generate_prompt(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """RC-08: SpyChatModel confirms effective_policy constraints are injected into sql_generate."""
    sql_spy = _SequenceSpyModel(
        [
            "SELECT order_id, dt, pay_amount FROM dwd_trade_orders_d "
            "WHERE dt >= '2026-12-03' AND is_test = 0 AND status = 'paid' LIMIT 50"
        ]
    )
    graph = _make_graph(seeded_env, tmp_path, tier_models={"tier_sql": sql_spy})
    res = _run(
        graph,
        {"session_id": "s_rc08", "user_id": "u1", "raw_query": "查最近 7 天有效订单明细"},
        thread_id="t_rc08",
    )
    assert res["status"] == "completed"
    assert len(sql_spy.prompts) >= 1
    prompt_text = sql_spy.prompts[0]
    assert "90" in prompt_text
    assert "SELECT *" in prompt_text or "dt" in prompt_text


def test_rc09_checkpoint3_feedback_retry_and_escalation_circuit_breaker(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """RC-09: First SELECT * triggers 1x FEEDBACK_RETRY; 2nd consecutive violation -> BLOCK."""
    # Case A: 1st attempt SELECT *, 2nd attempt valid SQL -> succeeds
    spy_recover = _SequenceSpyModel(
        [
            "SELECT * FROM dwd_trade_orders_d WHERE dt = '2026-12-09' LIMIT 10",
            "SELECT order_id, pay_amount FROM dwd_trade_orders_d WHERE dt = '2026-12-09' LIMIT 10",
        ]
    )
    graph_a = _make_graph(seeded_env, tmp_path / "a", tier_models={"tier_sql": spy_recover})
    res_a = _run(
        graph_a,
        {"session_id": "s_rc09_a", "user_id": "u1", "raw_query": "查昨天有效订单明细"},
        thread_id="t_rc09_a",
    )
    assert res_a["status"] == "completed"
    assert res_a["sop_path"] != "BLOCKED"
    assert len(spy_recover.prompts) == 2
    assert "SELECT *" in spy_recover.prompts[1] or "FORBID_SELECT_STAR" in spy_recover.prompts[1]

    # Case B: Both attempts return SELECT * -> circuit-breaks to BLOCK (no infinite loop)
    spy_fail = _SequenceSpyModel(
        [
            "SELECT * FROM dwd_trade_orders_d WHERE dt = '2026-12-09' LIMIT 10",
            "SELECT * FROM dwd_trade_orders_d WHERE dt = '2026-12-09' LIMIT 10",
        ]
    )
    graph_b = _make_graph(seeded_env, tmp_path / "b", tier_models={"tier_sql": spy_fail})
    res_b = _run(
        graph_b,
        {"session_id": "s_rc09_b", "user_id": "u1", "raw_query": "查昨天有效订单明细"},
        thread_id="t_rc09_b",
    )
    assert res_b["sop_path"] == "BLOCKED"
    assert "FORBID_SELECT_STAR" in res_b.get("blocked_reason", "")
    assert len(spy_fail.prompts) == 2


def test_rc10_self_heal_sql_cannot_bypass_policy_guardrails(
    seeded_env: tuple[Path, Path], tmp_path: Path
) -> None:
    """RC-10: If execute_and_deliver self-heal outputs violating SQL, Checkpoint 3 blocks it."""
    # 1st SQL passes AST (valid syntax, has dt) but fails in SQLite (no such column: bad_col)
    # 2nd SQL (self-heal) tries to bypass policy with SELECT * (forbidden)
    spy_bypass = _SequenceSpyModel(
        [
            "SELECT order_id, bad_col FROM dwd_trade_orders_d WHERE dt = '2026-12-09' LIMIT 10",
            "SELECT * FROM dwd_trade_orders_d WHERE dt = '2026-12-09' LIMIT 10",
        ]
    )
    graph = _make_graph(seeded_env, tmp_path, tier_models={"tier_sql": spy_bypass})
    res = _run(
        graph,
        {"session_id": "s_rc10", "user_id": "u1", "raw_query": "查昨天有效订单明细"},
        thread_id="t_rc10",
    )
    # Must NOT execute the violating SELECT * SQL
    assert "SELECT *" not in res.get("draft_sql", "")
    assert res.get("query_result", {}).get("ok") is False
