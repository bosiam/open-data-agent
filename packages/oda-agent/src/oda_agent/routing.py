"""Pure conditional-edge routing functions for the LangGraph StateGraph."""

from __future__ import annotations

from typing import Any

from oda_core.models import IntentType, SopPath

from oda_agent.offline_fallback import is_offline_ambiguous_cohort
from oda_agent.state import AgentState


def route_after_intake(state: AgentState) -> str:
    if state.get("blocked_reason"):
        return "blocked"
    if state.get("intent") in (
        IntentType.CHITCHAT.value,
        IntentType.ANOMALY_DIAGNOSIS.value,
    ):
        return "chitchat"
    return "continue"


def route_after_enhance(
    state: AgentState,
    *,
    has_fast_llm: bool,
    user_prefs: dict[str, Any],
) -> str:
    if state.get("blocked_reason"):
        return "blocked"
    if state.get("needs_clarification") and not state.get("clarified_details"):
        return "clarify"
    q = state.get("canonical_query", "")
    if (
        not has_fast_llm
        and is_offline_ambiguous_cohort(q)
        and not user_prefs.get("repurchase_window")
        and not state.get("clarified_details")
    ):
        return "clarify"
    return "match"


def route_after_match(state: AgentState) -> str:
    if state.get("blocked_reason"):
        return "blocked"
    if state.get("intent") == IntentType.META_QA.value:
        return "meta_qa"
    return "check"


def route_after_complexity(state: AgentState) -> str:
    return "blocked" if state.get("blocked_reason") else "draft"


def route_after_guardrails(
    state: AgentState,
    *,
    supported_dialects: set[str] | frozenset[str] | None = None,
) -> str:
    if state.get("blocked_reason"):
        return "blocked"
    if state.get("guardrail_retry_pending"):
        return "retry"
    if state.get("sql_only"):
        return "sql_only"
    if state["sop_path"] in (SopPath.PATH_B.value, SopPath.PATH_C.value):
        return "release_gate"
    target_dialect = state.get("target_dialect", "").lower()
    if supported_dialects and target_dialect and target_dialect not in supported_dialects:
        return "sql_only"
    return "execute"


def route_after_release_gate(state: AgentState) -> str:
    status = state.get("status")
    if status == "approved":
        return "commit"
    if status == "cancelled":
        return "cancel"
    return "revise"


def route_after_commit(state: AgentState) -> str:
    if state.get("approval_mode") == "staged":
        if state.get("current_stage"):
            return "next_stage"
        if state.get("draft_sql") and not state.get("ingestion_payload"):
            return "execute"
    return "archive"
