"""L3 Contract Tests for Prompt Context Injection & Spark/Flink/Hive sql_only delivery."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from oda_adapters.mock_adapters import MockBIAdapter
from oda_agent.graph import OpenDataAgentGraph
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_core.models import QueryExecutionResult, QueryExplainResult
from oda_hub.in_process_client import InProcessHubClient
from oda_hub.yaml_repository import YamlFileHubRepository


@dataclass
class _FakeResponse:
    content: str


class SpyChatModel:
    """Captures exact prompts sent by oda-agent nodes to verify context & tier injection."""

    def __init__(
        self,
        reply_sql: str = "SELECT dt, SUM(dau) AS total_dau FROM ads_traffic_dau_d GROUP BY dt",
    ) -> None:
        self.captured_prompts: list[str] = []
        self.reply_sql = reply_sql

    def invoke(self, messages: list[Any]) -> _FakeResponse:
        prompt_text = "\n".join(str(m.content) for m in messages)
        self.captured_prompts.append(prompt_text)
        return _FakeResponse(content=self.reply_sql)


class SpyQueryPort:
    def __init__(self) -> None:
        self.execute_calls = 0

    def explain_sql(self, sql: str, dialect: str = "sqlite") -> QueryExplainResult:
        return QueryExplainResult(ok=True, estimated_rows=10)

    def execute_readonly(
        self, sql: str, dialect: str = "sqlite", limit: int = 100
    ) -> QueryExecutionResult:
        self.execute_calls += 1
        return QueryExecutionResult(
            ok=True,
            columns=["dt", "total_dau"],
            rows=[{"dt": "2026-12-03", "total_dau": 100}],
            row_count=1,
        )


def _make_env(
    tmp_path: Path,
    seeded_env: tuple[Path, Path],
    sql_model: SpyChatModel | None = None,
    reasoning_model: SpyChatModel | None = None,
) -> tuple[OpenDataAgentGraph, SpyQueryPort]:
    pool_dir, _ = seeded_env
    runtime_db = tmp_path / "oda_runtime.db"
    spy_q = SpyQueryPort()
    tier_models: dict[Any, Any] = {}
    if sql_model is not None:
        tier_models["tier_sql"] = sql_model
    if reasoning_model is not None:
        tier_models["tier_reasoning"] = reasoning_model
    agent = OpenDataAgentGraph(
        hub_client=InProcessHubClient(YamlFileHubRepository(pool_dir)),
        query_port=spy_q,
        bi_port=MockBIAdapter(),
        runtime_store=SqliteRuntimeStore(runtime_db),
        checkpointer=SqliteCheckpointSaver(runtime_db),
        tier_models=tier_models or None,
    )
    return agent, spy_q


def test_prompt_injects_lineage_and_jobs_only_for_etl_intent(
    tmp_path: Path, seeded_env: tuple[Path, Path]
) -> None:
    """Verify Hub -> State -> Prompt wiring: DATA_QUERY has 0 lineage/jobs; ETL injects both."""
    sql_spy = SpyChatModel()
    reason_spy = SpyChatModel(reply_sql="Verified summary.")
    agent, _ = _make_env(tmp_path, seeded_env, sql_model=sql_spy, reasoning_model=reason_spy)

    # 1. Ordinary DATA_QUERY: tables + metrics injected, lineage & jobs NOT injected
    agent.graph.invoke(
        {
            "session_id": "s_p1",
            "thread_id": "t_p1",
            "user_id": "u_dev",
            "user_role": "user",
            "raw_query": "查昨天 DAU",
        },
        config={"configurable": {"thread_id": "t_p1"}},
    )
    assert len(sql_spy.captured_prompts) == 1
    p_query = sql_spy.captured_prompts[0]
    assert "Available catalog tables:" in p_query
    assert "ads_traffic_dau_d" in p_query
    assert "Recalled lineage" not in p_query
    assert len(reason_spy.captured_prompts) == 1

    # 2. ETL_OR_STREAM with sql_only: MUST inject catalog + unified lineage & job metadata
    sql_spy.captured_prompts.clear()
    res = agent.graph.invoke(
        {
            "session_id": "s_p2",
            "thread_id": "t_p2",
            "user_id": "u_dev",
            "user_role": "user",
            "raw_query": "帮我写一个 Spark 离线任务计算有效订单，查看上游依赖，只输出SQL",
        },
        config={"configurable": {"thread_id": "t_p2"}},
    )
    assert res["deliverable_status"] == "sql_only"
    assert len(sql_spy.captured_prompts) == 1
    p_etl = sql_spy.captured_prompts[0]
    assert "Target SQL dialect: spark" in p_etl
    assert "Available catalog tables:" in p_etl
    assert "Recalled lineage & jobs:" in p_etl
    assert "job=" in p_etl
    assert "type=" in p_etl


@pytest.mark.parametrize("engine", ["Spark", "Flink", "Hive"])
def test_job_sql_only_supports_spark_flink_hive_without_db_or_approval(
    tmp_path: Path, seeded_env: tuple[Path, Path], engine: str
) -> None:
    """Spark/Flink/Hive sql_only bypasses release_gate & DB execution but enforces L1 AST."""
    agent, spy_q = _make_env(tmp_path, seeded_env)
    out = agent.graph.invoke(
        {
            "session_id": f"s_{engine}",
            "thread_id": f"t_{engine}",
            "user_id": "u_eng",
            "user_role": "user",
            "raw_query": f"帮我写一个 {engine} SQL 离线任务统计销售额，只输出SQL我自己搬运执行",
        },
        config={"configurable": {"thread_id": f"t_{engine}"}},
    )
    assert "__interrupt__" not in out
    assert out["status"] == "completed"
    assert out["deliverable_status"] == "sql_only"
    assert out["target_dialect"] == engine.lower()
    assert spy_q.execute_calls == 0
    assert "```sql" in out["final_answer"]
    path = [step["node"] for step in out.get("execution_trace", [])]
    assert path == [
        "intake",
        "query_enhance",
        "context_match",
        "complexity_check",
        "compile_or_draft",
        "guardrails",
        "deliver_sql_only",
        "archive_memory",
    ]
    assert "execute_and_deliver" not in path
    assert "release_gate" not in path
