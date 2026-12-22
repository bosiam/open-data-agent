"""Mock BI, Batch DDL/Job, and JSONL Tracing adapters for MVP v0.1."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from oda_core.security import SqlglotValidator

_SECRET_PATTERN = re.compile(
    r"(sk-[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{12,}|"
    r"(?:password|passwd|pwd)\s*[:=]\s*(?:'[^']*'|\"[^\"]*\"|[^\s\"',}]+))",
    re.IGNORECASE,
)


def redact_sensitive(text: str) -> str:
    """Redact API keys and passwords before exporting trace logs (Langfuse/JSONL)."""
    return _SECRET_PATTERN.sub("[REDACTED]", text)


class MockBIAdapter:
    """Implements BIPort for MVP private preview drafts and public dashboard publishing."""

    def __init__(self) -> None:
        self._dashboards: dict[str, dict[str, Any]] = {}

    def create_draft_dashboard(
        self, title: str, sql: str, chart_spec: dict[str, Any]
    ) -> dict[str, Any]:
        draft_id = f"bi_draft_{len(self._dashboards) + 1:03d}"
        record = {
            "draft_id": draft_id,
            "title": title,
            "sql": sql,
            "chart_spec": chart_spec,
            "status": "draft",
            "preview_url": f"http://localhost:8000/bi/preview/{draft_id}",
        }
        self._dashboards[draft_id] = record
        return record

    def publish_dashboard(self, draft_id: str) -> dict[str, Any]:
        if draft_id not in self._dashboards:
            raise KeyError(f"BI draft not found: {draft_id}")
        self._dashboards[draft_id]["status"] = "published"
        self._dashboards[draft_id]["public_url"] = f"http://localhost:8000/bi/public/{draft_id}"
        return self._dashboards[draft_id]


class MockBatchAdapter:
    """Simulates DDL creation and batch job draft/publish lifecycle for MVP."""

    def __init__(self, snapshot_dir: str | Path | None = None) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._snapshot_dir = Path(snapshot_dir) if snapshot_dir else None
        self._validator = SqlglotValidator()

    def submit_draft_job(
        self, job_name: str, ddl_sql: str, dialect: str = "sqlite", schedule_cron: str = "0 2 * * *"
    ) -> dict[str, Any]:
        val = self._validator.validate_safe(
            ddl_sql, dialect=dialect, allow_ddl=True, default_limit=None
        )
        if not val.is_valid:
            raise ValueError(f"Invalid DDL draft: {'; '.join(val.violations)}")
        draft_id = f"batch_draft_{len(self._jobs) + 1:03d}"
        record = {
            "draft_id": draft_id,
            "job_name": job_name,
            "ddl_sql": ddl_sql,
            "dialect": dialect,
            "schedule_cron": schedule_cron,
            "status": "DRAFT",
        }
        self._jobs[draft_id] = record
        return record

    def publish_job(self, draft_id: str) -> dict[str, Any]:
        if draft_id not in self._jobs:
            raise KeyError(f"Batch draft not found: {draft_id}")
        record = self._jobs[draft_id]
        record["status"] = "ONLINE"
        if self._snapshot_dir:
            self._snapshot_dir.mkdir(parents=True, exist_ok=True)
            snap = self._snapshot_dir / f"published_{draft_id}.sql"
            snap.write_text(record["ddl_sql"], encoding="utf-8")
            record["snapshot_path"] = str(snap)
        return record


class JsonlFileTracingAdapter:
    """Zero-dependency per-step trace recorder implementing TracingPort."""

    def __init__(self, log_path: str | Path) -> None:
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def record_step(
        self,
        trace_id: str,
        session_id: str,
        node: str,
        payload: dict[str, Any],
    ) -> None:
        raw = json.dumps(
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "trace_id": trace_id,
                "session_id": session_id,
                "node": node,
                "payload": payload,
            },
            ensure_ascii=False,
            default=str,
        )
        safe_line = redact_sensitive(raw)
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(safe_line + "\n")

    def get_callbacks(
        self,
        trace_id: str,
        session_id: str,
        user_id: str,
    ) -> list[Any]:
        """Return external LangChain callbacks (empty locally; Langfuse adapter overrides)."""
        return []

    def query_traces(
        self,
        trace_id: str | None = None,
        session_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Query structured trace entries from the JSONL log by trace_id or session_id."""
        if not self.log_path.exists():
            return []
        matched: list[dict[str, Any]] = []
        for raw_line in self.log_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            entry = json.loads(line)
            if trace_id and entry.get("trace_id") != trace_id:
                continue
            if session_id and entry.get("session_id") != session_id:
                continue
            matched.append(entry)
        return matched[-limit:] if limit > 0 else matched

    @staticmethod
    def format_trace_timeline(entries: list[dict[str, Any]]) -> str:
        """Render trace spans into a human-readable ASCII timeline."""
        if not entries:
            return "(no trace entries found)"
        lines: list[str] = []
        total_ms = 0.0
        for idx, item in enumerate(entries, start=1):
            payload = item.get("payload", item)
            node = item.get("node", payload.get("node", "unknown"))
            outcome = payload.get("outcome", "ok")
            latency = float(payload.get("latency_ms", 0.0))
            total_ms += latency
            summary = payload.get("summary", "")
            tag = {"ok": "OK", "blocked": "BLOCK", "interrupted": "PAUSE", "error": "ERR"}.get(
                outcome, str(outcome).upper()
            )
            suffix = f" | {summary}" if summary else ""
            lines.append(f"  {idx:2d}. [{tag:<5}] {node:<20} ({latency:6.1f} ms){suffix}")
        header = (
            f"Trace: {entries[0].get('trace_id', '-')} | "
            f"Session: {entries[0].get('session_id', '-')} | "
            f"Steps: {len(entries)} | Total: {total_ms:.1f} ms"
        )
        return "\n".join([header, "-" * len(header), *lines])
