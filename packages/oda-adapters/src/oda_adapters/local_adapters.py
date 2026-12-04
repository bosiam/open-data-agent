"""SQLite demo QueryPort adapter and MockIngestionAdapter for MVP local quickstart."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from oda_core.models import QueryExecutionResult, QueryExplainResult
from oda_core.security import SqlglotValidator


class SqliteQueryAdapter:
    """Read-only SQLite QueryPort adapter for local demo warehouse and tests."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        self._validator = SqlglotValidator()

    def explain_sql(self, sql: str, dialect: str = "sqlite") -> QueryExplainResult:
        val = self._validator.validate_safe(
            sql, dialect=dialect, allow_ddl=False, default_limit=None
        )
        if not val.is_valid:
            return QueryExplainResult(ok=False, error="; ".join(val.violations))
        try:
            with sqlite3.connect(self.db_path) as conn:
                rows = conn.execute(f"EXPLAIN QUERY PLAN {val.normalized_sql}").fetchall()
                plan = "\n".join(str(r) for r in rows)
                return QueryExplainResult(ok=True, estimated_rows=len(rows) * 100, plan_text=plan)
        except Exception as exc:
            return QueryExplainResult(ok=False, error=str(exc))

    def execute_readonly(
        self, sql: str, dialect: str = "sqlite", limit: int = 100
    ) -> QueryExecutionResult:
        val = self._validator.validate_safe(
            sql, dialect=dialect, allow_ddl=False, default_limit=limit
        )
        if not val.is_valid:
            return QueryExecutionResult(ok=False, error="; ".join(val.violations))
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                cur = conn.execute(val.normalized_sql)
                fetched = cur.fetchall()
                columns = [desc[0] for desc in (cur.description or [])]
                rows = [dict(r) for r in fetched]
                return QueryExecutionResult(
                    ok=True, columns=columns, rows=rows, row_count=len(rows)
                )
        except Exception as exc:
            return QueryExecutionResult(ok=False, error=str(exc))


class MockIngestionAdapter:
    """Mock IngestionPort adapter simulating MySQL -> ClickHouse/Hive sync specs & lifecycle."""

    def __init__(self) -> None:
        self._drafts: dict[str, dict[str, Any]] = {}

    def generate_sync_spec(
        self, source_urn: str, target_urn: str, incremental_column: str | None = None
    ) -> dict[str, Any]:
        return {
            "engine": "mock_seatunnel",
            "source_urn": source_urn,
            "target_urn": target_urn,
            "mode": "incremental" if incremental_column else "full",
            "incremental_column": incremental_column,
            "parallelism": 2,
        }

    def submit_draft_sync(self, spec: dict[str, Any]) -> dict[str, Any]:
        draft_id = f"sync_draft_{len(self._drafts) + 1:03d}"
        record = {"draft_id": draft_id, "status": "DRAFT", "spec": spec}
        self._drafts[draft_id] = record
        return record

    def publish_sync(self, draft_id: str) -> dict[str, Any]:
        if draft_id not in self._drafts:
            raise KeyError(f"Sync draft not found: {draft_id}")
        self._drafts[draft_id]["status"] = "ONLINE"
        return self._drafts[draft_id]
