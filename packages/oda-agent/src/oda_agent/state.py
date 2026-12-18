"""Shared LangGraph AgentState schema, stage metadata, and A-class security/param helpers."""

from __future__ import annotations

import operator
import re
from typing import Annotated, Any, TypedDict

# A-class security & explicit key:value parameter extractors (allowlisted by AM-05)
_PLAINTEXT_PWD_RE = re.compile(r"(password|passwd|pwd)\s*[:=]\s*\S+", re.IGNORECASE)
_IP_RE = re.compile(r"ip\s*[:=]\s*([0-9A-Za-z._-]+)", re.IGNORECASE)
_PORT_RE = re.compile(r"port\s*[:=]\s*(\d+)", re.IGNORECASE)
_TABLE_RE = re.compile(r"table\s*[:=]\s*([A-Za-z0-9_]+)", re.IGNORECASE)

_STAGE_APPROVER_MAP: dict[str, str] = {
    "metric": "metric_owner",
    "ddl_job": "data_eng_owner",
    "bi": "bi_owner",
}


def strip_markdown_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        first_nl = text.find("\n")
        text = text[first_nl + 1 :] if first_nl != -1 else text.lstrip("`")
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


class AgentState(TypedDict, total=False):
    # --- Session, Identity & Trace ---
    session_id: str
    thread_id: str
    task_id: str
    trace_id: str
    user_id: str
    user_role: str
    allowed_tool_groups: list[str]
    execution_trace: Annotated[list[dict[str, Any]], operator.add]

    # --- Intake, Query Enhancement & Clarification ---
    raw_query: str
    canonical_query: str
    intent: str
    sop_path: str
    domain: str
    target_dialect: str
    matched_skills: list[str]
    sql_only: bool
    inline_chart: bool
    chart_type: str
    needs_clarification: bool
    clarification_question: str
    clarified_details: str
    requested_time_range_days: int | None

    # --- Recalled Context & Policy ---
    recalled_metrics: list[dict[str, Any]]
    recalled_tables: list[dict[str, Any]]
    recalled_lineage: list[dict[str, Any]]
    recalled_jobs: list[dict[str, Any]]
    recalled_dashboards: list[dict[str, Any]]
    recalled_data_sources: list[dict[str, Any]]
    effective_policy: dict[str, Any]
    policy_warnings: list[str]

    # --- Drafting, Guardrails & Ingestion ---
    draft_metric_path: str
    draft_metric_spec: dict[str, Any]
    draft_sql: str
    draft_ddl: str
    bi_draft: dict[str, Any]
    matched_existing_job: dict[str, Any]
    ingestion_payload: dict[str, Any]
    guardrail_retry_count: int
    guardrail_retry_pending: bool

    # --- Release Gate, Staged Loop & Delivery ---
    approval_mode: str
    stage_queue: list[str]
    current_stage: str
    committed_stages: list[str]
    bundle_id: str
    revision_feedback: str
    revision_count: int
    query_result: dict[str, Any]
    chart_spec: dict[str, Any]
    soft_guidance: str
    deliverable_status: str
    blocked_reason: str
    final_answer: str
    status: str
