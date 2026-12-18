"""Typing contract for OpenDataAgentGraph node mixins (zero runtime overhead)."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from oda_core.models import (
        BlacklistRule,
        DataSource,
        EffectivePolicy,
        IntentClassification,
        MetricSpec,
    )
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
    from oda_agent.prompt_loader import PromptLoader
    from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore
    from oda_agent.state import AgentState


class GraphHostMixin:
    """Declares typed host attributes and cross-mixin methods for mypy."""

    if TYPE_CHECKING:
        hub_client: HubClient
        query_port: QueryPort
        bi_port: BIPort
        ingestion_port: IngestionPort | None
        catalog_port: CatalogPort | None
        skill_registry: SkillRegistryPort | None
        runtime_store: SqliteRuntimeStore
        checkpointer: SqliteCheckpointSaver
        tracing_adapter: Any | None
        chat_model: Any | None
        tier_models: dict[ModelTier, Any]
        validator: SqlglotValidator
        policy_engine: PolicyEnginePort
        prompts: PromptLoader
        max_revisions: int

        @property
        def reference_date(self) -> date: ...

        def _get_model(self, tier: ModelTier) -> Any | None: ...
        def _trace(self, state: AgentState, node: str, payload: dict[str, Any]) -> None: ...
        def _classify_intent_with_llm(self, query: str) -> IntentClassification | None: ...
        def _classify_intent(self, query: str) -> IntentClassification: ...
        def _rewrite_followup_with_llm(
            self, raw_query: str, summaries: list[dict[str, Any]]
        ) -> str | None: ...
        def _synthesize_chitchat_with_llm(self, state: AgentState) -> str | None: ...
        def _synthesize_meta_qa_with_llm(
            self, raw_query: str, catalog_context: str
        ) -> str | None: ...
        def _synthesize_answer_with_llm(
            self, state: AgentState, rows: list[dict[str, Any]], row_count: int
        ) -> str | None: ...
        def _generate_sql_with_llm(
            self, state: AgentState, error_feedback: str | None = None
        ) -> str | None: ...
        @staticmethod
        def _format_policy_prompt_context(policy_dict: dict[str, Any] | None) -> str: ...
        def _resolve_state_policy(
            self,
            state: AgentState,
            tables: list[dict[str, Any]],
            mentioned_sources: list[DataSource] | None = None,
        ) -> EffectivePolicy: ...
        @staticmethod
        def _pick_target_olap_source(
            sources: list[DataSource], q_lower: str
        ) -> DataSource | None: ...
        @staticmethod
        def _is_pure_metric_create(state: AgentState, q: str) -> bool: ...
        @staticmethod
        def _parse_create_table_metadata(
            ddl: str, dialect: str
        ) -> tuple[str, str, list[Any]] | None: ...
        def _collect_blacklist_rules(self, state: AgentState) -> list[BlacklistRule]: ...
        def _load_effective_policy(
            self, state: AgentState, sql: str | None = None, dialect: str = "sqlite"
        ) -> EffectivePolicy: ...
        def _draft_metric_spec(
            self, state: AgentState, tables: list[dict[str, Any]], feedback: str
        ) -> MetricSpec: ...
