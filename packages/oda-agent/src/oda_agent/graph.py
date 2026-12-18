"""LangGraph StateGraph assembly shell for open-data-agent.

Strict architectural invariants:
1. oda-agent NEVER imports oda-hub storage directly (control plane goes through HubClient).
2. Domain-agnostic kernel: ZERO hardcoded business table names, metric IDs, or enum literals.
3. All node implementations live in `oda_agent/nodes/*`, pure edges in `routing.py`,
   state schema in `state.py`, and 0-token offline fallbacks in `offline_fallback.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

from langgraph.graph import END, START, StateGraph
from oda_core.policy import DefaultPolicyEngine
from oda_core.ports import (
    BIPort,
    CatalogPort,
    HubClient,
    IngestionPort,
    PolicyEnginePort,
    QueryPort,
    SkillRegistryPort,
)
from oda_core.security import SqlglotValidator

from oda_agent.model_router import ModelTier
from oda_agent.nodes.compile_draft import CompileDraftMixin
from oda_agent.nodes.complexity import ComplexityMixin
from oda_agent.nodes.context_meta import ContextMetaMixin
from oda_agent.nodes.delivery_release import DeliveryReleaseMixin
from oda_agent.nodes.guardrails import GuardrailsMixin
from oda_agent.nodes.intake import IntakeMixin
from oda_agent.nodes.llm_helpers import LlmHelpersMixin
from oda_agent.prompt_loader import PromptLoader
from oda_agent.routing import (
    route_after_commit,
    route_after_complexity,
    route_after_enhance,
    route_after_guardrails,
    route_after_intake,
    route_after_match,
    route_after_release_gate,
)
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
from oda_agent.state import AgentState
from oda_agent.tracing_wrapper import wrap_traced_node

__all__ = ["AgentState", "OpenDataAgentGraph"]


class OpenDataAgentGraph(
    IntakeMixin,
    ContextMetaMixin,
    ComplexityMixin,
    CompileDraftMixin,
    GuardrailsMixin,
    DeliveryReleaseMixin,
    LlmHelpersMixin,
):
    """Compiles and runs the deterministic LangGraph StateGraph with SQLite persistence."""

    def __init__(
        self,
        hub_client: HubClient,
        query_port: QueryPort,
        bi_port: BIPort,
        runtime_store: SqliteRuntimeStore,
        checkpointer: SqliteCheckpointSaver,
        ingestion_port: IngestionPort | None = None,
        catalog_port: CatalogPort | None = None,
        skill_registry: SkillRegistryPort | None = None,
        tracing_adapter: Any | None = None,
        chat_model: Any | None = None,
        tier_models: dict[ModelTier, Any] | None = None,
        reference_date: date | None = None,
        prompt_loader: PromptLoader | None = None,
        policy_engine: PolicyEnginePort | None = None,
        max_revisions: int = 3,
    ) -> None:
        self.hub_client = hub_client
        self.query_port = query_port
        self.bi_port = bi_port
        self.ingestion_port = ingestion_port
        self.catalog_port = catalog_port
        self.skill_registry = skill_registry
        self.runtime_store = runtime_store
        self.checkpointer = checkpointer
        self.tracing_adapter = tracing_adapter
        self.chat_model = chat_model
        self.tier_models: dict[ModelTier, Any] = dict(tier_models or {})
        self.validator = SqlglotValidator()
        self.policy_engine: PolicyEnginePort = policy_engine or DefaultPolicyEngine(
            validator=self.validator
        )
        self.prompts = prompt_loader or PromptLoader()
        self._fixed_reference_date = reference_date
        self.max_revisions = max_revisions
        self.graph = self._build_graph()

    @property
    def reference_date(self) -> date:
        """Dynamic current date unless pinned by caller/tests."""
        return self._fixed_reference_date or date.today()

    def _trace(self, state: AgentState, node: str, payload: dict[str, Any]) -> None:
        if self.tracing_adapter is not None:
            self.tracing_adapter.record_step(
                trace_id=state.get("trace_id", "trace_default"),
                session_id=state.get("session_id", "sess_default"),
                node=node,
                payload=payload,
            )

    def build_invoke_config(
        self, thread_id: str, trace_id: str, session_id: str, user_id: str
    ) -> dict[str, Any]:
        """Build LangGraph invoke config with optional external Langfuse/OTel callbacks."""
        callbacks: list[Any] = []
        if self.tracing_adapter is not None and hasattr(self.tracing_adapter, "get_callbacks"):
            callbacks = self.tracing_adapter.get_callbacks(trace_id, session_id, user_id)
        cfg: dict[str, Any] = {
            "configurable": {"thread_id": thread_id},
            "metadata": {
                "trace_id": trace_id,
                "langfuse_session_id": session_id,
                "langfuse_user_id": user_id,
            },
        }
        if callbacks:
            cfg["callbacks"] = callbacks
        return cfg

    def _wrap_node(
        self, node_name: str, fn: Callable[[AgentState], dict[str, Any]]
    ) -> Any:
        """Uniform full-path tracer wrapping every graph node (zero missed spans)."""
        return wrap_traced_node(
            node_name,
            fn,
            tracing_adapter=self.tracing_adapter,
            record_trace=self._trace,
        )

    def _route_after_enhance(self, state: AgentState) -> str:
        prefs = self.runtime_store.get_user_preferences(state["user_id"])
        return route_after_enhance(
            state, has_fast_llm=self._get_model("tier_fast") is not None, user_prefs=prefs
        )

    def _route_after_guardrails(self, state: AgentState) -> str:
        supported = getattr(self.query_port, "supported_dialects", None)
        return route_after_guardrails(state, supported_dialects=supported)

    def _build_graph(self) -> Any:
        builder = StateGraph(AgentState)
        nodes = [
            ("intake", self._node_intake),
            ("deliver_chitchat", self._node_deliver_chitchat),
            ("query_enhance", self._node_query_enhance),
            ("clarify", self._node_clarify),
            ("context_match", self._node_context_match),
            ("deliver_meta_qa", self._node_deliver_meta_qa),
            ("complexity_check", self._node_complexity_check),
            ("compile_or_draft", self._node_compile_or_draft),
            ("guardrails", self._node_guardrails),
            ("deliver_sql_only", self._node_deliver_sql_only),
            ("execute_and_deliver", self._node_execute_and_deliver),
            ("release_gate", self._node_release_gate),
            ("atomic_commit", self._node_atomic_commit),
            ("blocked_refusal", self._node_blocked_refusal),
            ("archive_memory", self._node_archive_memory),
        ]
        for node_name, node_fn in nodes:
            builder.add_node(node_name, self._wrap_node(node_name, node_fn))

        builder.add_edge(START, "intake")
        builder.add_conditional_edges(
            "intake",
            route_after_intake,
            {
                "blocked": "blocked_refusal",
                "chitchat": "deliver_chitchat",
                "continue": "query_enhance",
            },
        )
        builder.add_edge("deliver_chitchat", "archive_memory")
        builder.add_conditional_edges(
            "query_enhance",
            self._route_after_enhance,
            {"blocked": "blocked_refusal", "clarify": "clarify", "match": "context_match"},
        )
        builder.add_edge("clarify", "context_match")
        builder.add_conditional_edges(
            "context_match",
            route_after_match,
            {
                "blocked": "blocked_refusal",
                "meta_qa": "deliver_meta_qa",
                "check": "complexity_check",
            },
        )
        builder.add_edge("deliver_meta_qa", "archive_memory")
        builder.add_conditional_edges(
            "complexity_check",
            route_after_complexity,
            {"blocked": "blocked_refusal", "draft": "compile_or_draft"},
        )
        builder.add_edge("compile_or_draft", "guardrails")
        builder.add_conditional_edges(
            "guardrails",
            self._route_after_guardrails,
            {
                "blocked": "blocked_refusal",
                "retry": "compile_or_draft",
                "sql_only": "deliver_sql_only",
                "execute": "execute_and_deliver",
                "release_gate": "release_gate",
            },
        )
        builder.add_edge("deliver_sql_only", "archive_memory")
        builder.add_edge("execute_and_deliver", "archive_memory")
        builder.add_conditional_edges(
            "release_gate",
            route_after_release_gate,
            {"commit": "atomic_commit", "revise": "compile_or_draft", "cancel": "archive_memory"},
        )
        builder.add_conditional_edges(
            "atomic_commit",
            route_after_commit,
            {
                "next_stage": "compile_or_draft",
                "execute": "execute_and_deliver",
                "archive": "archive_memory",
            },
        )
        builder.add_edge("blocked_refusal", "archive_memory")
        builder.add_edge("archive_memory", END)
        return builder.compile(checkpointer=self.checkpointer)
