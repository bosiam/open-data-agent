"""L3 Integration Tests for sql_only path (0 DB executions, still enforces L1 AST guardrails)."""

from __future__ import annotations

import shutil
from pathlib import Path

from oda_adapters.mock_adapters import MockBIAdapter
from oda_agent.graph import OpenDataAgentGraph
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_core.models import QueryExecutionResult, QueryExplainResult, UserRole
from oda_hub.in_process_client import InProcessHubClient
from oda_hub.yaml_repository import YamlFileHubRepository

SEED_DIR = Path(__file__).resolve().parents[2] / "data_pool"


class SpyQueryPort:
    """QueryPort spy that counts executions to prove sql_only makes 0 DB calls."""

    def __init__(self) -> None:
        self.execute_calls = 0

    def explain_sql(self, sql: str, dialect: str = "sqlite") -> QueryExplainResult:
        return QueryExplainResult(ok=True, estimated_rows=10)

    def execute_readonly(
        self, sql: str, dialect: str = "sqlite", limit: int = 100
    ) -> QueryExecutionResult:
        self.execute_calls += 1
        return QueryExecutionResult(ok=True, columns=[], rows=[], row_count=0)


def _make_spy_agent(tmp_path: Path) -> tuple[OpenDataAgentGraph, SpyQueryPort]:
    pool_dir = tmp_path / "data_pool"
    shutil.copytree(SEED_DIR, pool_dir)
    runtime_db = tmp_path / "oda_runtime.db"
    spy = SpyQueryPort()
    agent = OpenDataAgentGraph(
        hub_client=InProcessHubClient(YamlFileHubRepository(pool_dir)),
        query_port=spy,
        bi_port=MockBIAdapter(),
        runtime_store=SqliteRuntimeStore(runtime_db),
        checkpointer=SqliteCheckpointSaver(runtime_db),
    )
    return agent, spy


def test_sql_only_via_natural_language_skips_db_execution(tmp_path: Path) -> None:
    agent, spy = _make_spy_agent(tmp_path)
    out = agent.graph.invoke(
        {
            "session_id": "s_sql1",
            "thread_id": "t_sql1",
            "user_id": "u_user_1",
            "user_role": UserRole.USER.value,
            "raw_query": "帮我只生成SQL统计最近 7 天每天的 DAU，不用执行",
        },
        config={"configurable": {"thread_id": "t_sql1"}},
    )
    assert out["status"] == "completed"
    assert out["deliverable_status"] == "sql_only"
    assert "SELECT" in out["draft_sql"].upper()
    assert spy.execute_calls == 0


def test_sql_only_still_blocks_destructive_and_sensitive_sql(tmp_path: Path) -> None:
    agent, spy = _make_spy_agent(tmp_path)
    out = agent.graph.invoke(
        {
            "session_id": "s_sql2",
            "thread_id": "t_sql2",
            "user_id": "u_user_1",
            "user_role": UserRole.USER.value,
            "sql_only": True,
            "raw_query": "只生成SQL导出手机号并 DROP TABLE tmp_old_users",
        },
        config={"configurable": {"thread_id": "t_sql2"}},
    )
    assert out["status"] == "rejected"
    assert "DESTRUCTIVE_INTENT_FORBIDDEN" in out["blocked_reason"]
    assert spy.execute_calls == 0
