"""SQLite runtime persistence (sessions, summaries, memory, audit, checkpoints)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)


class SqliteRuntimeStore:
    """Persists dynamic runtime state in oda_runtime.db (MVP SQLite -> Prod Postgres)."""

    def __init__(self, db_path: str | Path = "oda_runtime.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS task_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS session_turn_summaries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    turn_index INTEGER NOT NULL,
                    user_query TEXT NOT NULL,
                    canonical_query TEXT NOT NULL,
                    metric_and_plan_summary TEXT NOT NULL,
                    key_numeric_result TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS user_preferences (
                    user_id TEXT PRIMARY KEY,
                    prefs_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS memory_cases (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    domain TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    query TEXT NOT NULL,
                    sql_or_draft TEXT NOT NULL,
                    is_bad_case INTEGER NOT NULL DEFAULT 0,
                    feedback TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def append_message(self, session_id: str, user_id: str, role: str, content: str) -> None:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO task_messages (session_id, user_id, role, content, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (session_id, user_id, role, content, now),
            )

    def save_turn_summary(
        self,
        session_id: str,
        user_query: str,
        canonical_query: str,
        metric_and_plan_summary: str,
        key_numeric_result: str,
    ) -> None:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(turn_index), 0) AS max_turn "
                "FROM session_turn_summaries WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            next_turn = int(row["max_turn"]) + 1
            conn.execute(
                "INSERT INTO session_turn_summaries "
                "(session_id, turn_index, user_query, canonical_query, "
                "metric_and_plan_summary, key_numeric_result, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    next_turn,
                    user_query,
                    canonical_query,
                    metric_and_plan_summary,
                    key_numeric_result,
                    now,
                ),
            )

    def get_recent_turn_summaries(self, session_id: str, limit: int = 5) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT turn_index, user_query, canonical_query, "
                "metric_and_plan_summary, key_numeric_result "
                "FROM session_turn_summaries WHERE session_id = ? "
                "ORDER BY turn_index DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def set_user_preferences(self, user_id: str, prefs: dict[str, Any]) -> None:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO user_preferences (user_id, prefs_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET prefs_json=excluded.prefs_json, "
                "updated_at=excluded.updated_at",
                (user_id, json.dumps(prefs, ensure_ascii=False), now),
            )

    def get_user_preferences(self, user_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT prefs_json FROM user_preferences WHERE user_id = ?", (user_id,)
            ).fetchone()
        return json.loads(row["prefs_json"]) if row else {}

    def save_memory_case(
        self,
        domain: str,
        user_id: str,
        query: str,
        sql_or_draft: str,
        is_bad_case: bool = False,
        feedback: str = "",
    ) -> None:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO memory_cases "
                "(domain, user_id, query, sql_or_draft, is_bad_case, feedback, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (domain, user_id, query, sql_or_draft, int(is_bad_case), feedback, now),
            )

    def list_memory_cases(self, is_bad_case: bool | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if is_bad_case is None:
                rows = conn.execute("SELECT * FROM memory_cases ORDER BY id ASC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM memory_cases WHERE is_bad_case = ? ORDER BY id ASC",
                    (int(is_bad_case),),
                ).fetchall()
        return [dict(r) for r in rows]

    def record_audit(self, session_id: str, user_id: str, event_type: str, detail: str) -> None:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO audit_logs (session_id, user_id, event_type, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (session_id, user_id, event_type, detail, now),
            )

    def list_audit_logs(self, session_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if session_id:
                rows = conn.execute(
                    "SELECT * FROM audit_logs WHERE session_id = ? ORDER BY id ASC", (session_id,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM audit_logs ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]


class SqliteCheckpointSaver(BaseCheckpointSaver[str]):
    """Lightweight stdlib SQLite LangGraph Checkpointer surviving full process restarts."""

    def __init__(self, db_path: str | Path = "oda_runtime.db") -> None:
        super().__init__()
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS lg_checkpoints (
                    thread_id TEXT NOT NULL,
                    checkpoint_ns TEXT NOT NULL,
                    checkpoint_id TEXT NOT NULL,
                    parent_checkpoint_id TEXT,
                    type TEXT NOT NULL,
                    checkpoint BLOB NOT NULL,
                    metadata_type TEXT NOT NULL,
                    metadata BLOB NOT NULL,
                    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
                );
                CREATE TABLE IF NOT EXISTS lg_writes (
                    thread_id TEXT NOT NULL,
                    checkpoint_ns TEXT NOT NULL,
                    checkpoint_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    idx INTEGER NOT NULL,
                    channel TEXT NOT NULL,
                    type TEXT NOT NULL,
                    value BLOB NOT NULL,
                    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
                );
                """
            )

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        thread_id = config["configurable"]["thread_id"]
        checkpoint_ns = config["configurable"].get("checkpoint_ns", "")
        parent_id = config["configurable"].get("checkpoint_id")
        cp_type, cp_blob = self.serde.dumps_typed(checkpoint)
        md_type, md_blob = self.serde.dumps_typed(metadata)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO lg_checkpoints "
                "(thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, "
                "type, checkpoint, metadata_type, metadata) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    thread_id,
                    checkpoint_ns,
                    checkpoint["id"],
                    parent_id,
                    cp_type,
                    cp_blob,
                    md_type,
                    md_blob,
                ),
            )
        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint["id"],
            }
        }

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        thread_id = config["configurable"]["thread_id"]
        checkpoint_ns = config["configurable"].get("checkpoint_ns", "")
        checkpoint_id = config["configurable"]["checkpoint_id"]
        with sqlite3.connect(self.db_path) as conn:
            for idx, (channel, value) in enumerate(writes):
                val_type, val_blob = self.serde.dumps_typed(value)
                conn.execute(
                    "INSERT OR REPLACE INTO lg_writes "
                    "(thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, type, value) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        thread_id,
                        checkpoint_ns,
                        checkpoint_id,
                        task_id,
                        idx,
                        channel,
                        val_type,
                        val_blob,
                    ),
                )

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        thread_id = config["configurable"]["thread_id"]
        checkpoint_ns = config["configurable"].get("checkpoint_ns", "")
        checkpoint_id = config["configurable"].get("checkpoint_id")
        with sqlite3.connect(self.db_path) as conn:
            if checkpoint_id:
                row = conn.execute(
                    "SELECT checkpoint_id, parent_checkpoint_id, type, checkpoint, "
                    "metadata_type, metadata FROM lg_checkpoints "
                    "WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?",
                    (thread_id, checkpoint_ns, checkpoint_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT checkpoint_id, parent_checkpoint_id, type, checkpoint, "
                    "metadata_type, metadata FROM lg_checkpoints "
                    "WHERE thread_id = ? AND checkpoint_ns = ? "
                    "ORDER BY rowid DESC LIMIT 1",
                    (thread_id, checkpoint_ns),
                ).fetchone()
            if not row:
                return None

            cp_id, parent_id, cp_type, cp_blob, md_type, md_blob = row
            checkpoint = self.serde.loads_typed((cp_type, cp_blob))
            metadata = self.serde.loads_typed((md_type, md_blob))
            write_rows = conn.execute(
                "SELECT task_id, channel, type, value FROM lg_writes "
                "WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ? "
                "ORDER BY idx ASC",
                (thread_id, checkpoint_ns, cp_id),
            ).fetchall()
            pending_writes = [
                (t_id, ch, self.serde.loads_typed((v_type, v_blob)))
                for t_id, ch, v_type, v_blob in write_rows
            ]

        parent_cfg: RunnableConfig | None = (
            {
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": parent_id,
                }
            }
            if parent_id
            else None
        )
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": cp_id,
                }
            },
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=parent_cfg,
            pending_writes=pending_writes,
        )

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        if not config:
            return iter(())
        tup = self.get_tuple(config)
        return iter([tup] if tup else [])
