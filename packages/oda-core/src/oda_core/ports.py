"""Vendor-neutral SPI Protocol interfaces for open-data-agent."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from oda_core.models import (
    AllowedStatement,
    BlacklistRule,
    CatalogBusinessOverlay,
    CatalogPhysicalMirror,
    ContextRecallRequest,
    ContextRecallResponse,
    DataSource,
    EffectivePolicy,
    GovernanceRule,
    JobSpec,
    LineageEdge,
    MetricSpec,
    PolicyEvaluationResult,
    QueryExecutionResult,
    QueryExplainResult,
    ReleaseBundle,
    ReleaseDecision,
    RolePolicy,
    SqlValidationResult,
)


@runtime_checkable
class HubRepository(Protocol):
    """Storage abstraction for oda-hub (YamlFileHubRepository in MVP -> SqlAlchemyHubRepository)."""

    def list_data_sources(self) -> list[DataSource]: ...
    def list_physical_mirrors(self) -> list[CatalogPhysicalMirror]: ...
    def list_business_overlays(self) -> list[CatalogBusinessOverlay]: ...
    def list_metrics(self, active_only: bool = True) -> list[MetricSpec]: ...
    def list_lineage(self) -> list[LineageEdge]: ...
    def list_jobs(self) -> list[JobSpec]: ...
    def list_blacklists(self, active_only: bool = True) -> list[BlacklistRule]: ...
    def list_governance_rules(self, active_only: bool = True) -> list[GovernanceRule]: ...
    def list_role_policies(self) -> list[RolePolicy]: ...

    def register_data_source(self, source: DataSource) -> DataSource: ...
    def add_lineage_edge(self, edge: LineageEdge) -> LineageEdge: ...
    def register_job(self, job: JobSpec) -> JobSpec: ...

    def sync_physical_mirror(self, mirror: CatalogPhysicalMirror) -> CatalogBusinessOverlay | None:
        """Upsert physical mirror ONLY; never overwrite business overlay fields.
        If a referenced column was dropped, marks overlay.drift_warning = True.
        """
        ...

    def save_metric_draft(self, metric: MetricSpec) -> str:
        """Persist an agent-produced metric draft without overwriting active manual specs."""
        ...

    def save_release_bundle(self, bundle: ReleaseBundle) -> ReleaseBundle: ...
    def get_release_bundle(self, bundle_id: str) -> ReleaseBundle | None: ...
    def list_release_bundles(self) -> list[ReleaseBundle]: ...
    def disable_metric(self, metric_id: str) -> MetricSpec:
        """Soft-disable only (No Physical Delete)."""
        ...


@runtime_checkable
class HubClient(Protocol):
    """Strict boundary between oda-agent and oda-hub (InProcessHubClient | HttpHubClient)."""

    def recall_context(self, request: ContextRecallRequest) -> ContextRecallResponse: ...
    def upsert_metric_draft(self, metric: MetricSpec) -> str: ...
    def promote_metric_draft(self, draft_path: str) -> MetricSpec | None: ...
    def submit_release_bundle(self, bundle: ReleaseBundle) -> ReleaseBundle: ...
    def decide_release(self, bundle_id: str, decision: ReleaseDecision) -> ReleaseBundle: ...
    def find_data_source(self, host: str, port: int) -> DataSource | None: ...
    def list_data_sources(self) -> list[DataSource]: ...
    def list_metrics(self, active_only: bool = True) -> list[MetricSpec]: ...
    def list_physical_mirrors(self) -> list[CatalogPhysicalMirror]: ...
    def register_data_source(self, source: DataSource) -> DataSource: ...
    def sync_physical_mirror(
        self, mirror: CatalogPhysicalMirror
    ) -> CatalogBusinessOverlay | None: ...
    def add_lineage_edge(self, edge: LineageEdge) -> LineageEdge: ...
    def register_job(self, job: JobSpec) -> JobSpec: ...
    def list_blacklists(self) -> list[BlacklistRule]: ...
    def list_governance_rules(self, active_only: bool = True) -> list[GovernanceRule]: ...


@runtime_checkable
class CatalogPort(Protocol):
    """Pull-based schema sniffer for external data sources (no external instrumentation needed)."""

    def sniff_table(self, source: DataSource, table_name: str) -> CatalogPhysicalMirror: ...


@runtime_checkable
class SqlEnginePort(Protocol):
    """Multi-dialect SQL AST safety validator, guardrail injector, and transpiler."""

    def validate_safe(
        self,
        sql: str,
        dialect: str = "sqlite",
        blacklists: list[BlacklistRule] | None = None,
        allow_ddl: bool = False,
        default_limit: int | None = 100,
        allowed_statements: frozenset[AllowedStatement] | None = None,
    ) -> SqlValidationResult: ...

    def transpile(self, sql: str, read_dialect: str, write_dialect: str) -> str: ...


@runtime_checkable
class QueryPort(Protocol):
    """Read-only data warehouse query execution port."""

    def explain_sql(self, sql: str, dialect: str = "sqlite") -> QueryExplainResult: ...
    def execute_readonly(
        self, sql: str, dialect: str = "sqlite", limit: int = 100
    ) -> QueryExecutionResult: ...


@runtime_checkable
class IngestionPort(Protocol):
    """Heterogeneous data ingestion port (e.g., MySQL -> ClickHouse/Hive via SeaTunnel/DataX)."""

    def generate_sync_spec(
        self, source_urn: str, target_urn: str, incremental_column: str | None = None
    ) -> dict[str, Any]: ...

    def submit_draft_sync(self, spec: dict[str, Any]) -> dict[str, Any]: ...
    def publish_sync(self, draft_id: str) -> dict[str, Any]: ...


@runtime_checkable
class BIPort(Protocol):
    """BI dashboard draft & publish port."""

    def create_draft_dashboard(
        self, title: str, sql: str, chart_spec: dict[str, Any]
    ) -> dict[str, Any]: ...

    def publish_dashboard(self, draft_id: str) -> dict[str, Any]: ...


@runtime_checkable
class SkillRegistryPort(Protocol):
    """Progressive-disclosure registry for domain SKILL.md assets."""

    def list_skill_summaries(self) -> list[dict[str, str]]: ...
    def match_skills(self, query: str) -> list[dict[str, str]]: ...
    def load_skill(self, skill_id: str) -> str: ...


@runtime_checkable
class EmbeddingPort(Protocol):
    """Pluggable text embedding provider (HashEmbedding / OpenAI / Gemini / BGE)."""

    def embed(self, texts: list[str]) -> list[list[float]]: ...


@runtime_checkable
class VectorIndexPort(Protocol):
    """Pluggable vector index SPI (InMemoryVectorIndex -> pgvector / Qdrant / Milvus)."""

    def upsert(
        self,
        doc_id: str,
        text: str,
        vector: list[float],
        metadata: dict[str, Any] | None = None,
    ) -> None: ...

    def search(
        self,
        query_vector: list[float],
        top_k: int = 5,
        allowed_ids: set[str] | None = None,
    ) -> list[tuple[str, float]]: ...


@runtime_checkable
class TracingPort(Protocol):
    """Unified tracing SPI: lightweight node spans + optional Langfuse/OTel CallbackHandlers."""

    def record_step(
        self,
        trace_id: str,
        session_id: str,
        node: str,
        payload: dict[str, Any],
    ) -> None: ...

    def get_callbacks(
        self,
        trace_id: str,
        session_id: str,
        user_id: str,
    ) -> list[Any]: ...


@runtime_checkable
class PolicyEnginePort(Protocol):
    """Declarative governance policy resolver & multi-stage gate evaluator."""

    def resolve_effective_policy(
        self,
        rules: list[GovernanceRule],
        *,
        domain: str | None = None,
        role: str | None = None,
        datasource_id: str | None = None,
        table_urns: list[str] | None = None,
    ) -> EffectivePolicy: ...

    def compute_global_time_range_ceiling(
        self,
        rules: list[GovernanceRule],
        *,
        role: str | None = None,
    ) -> int | None: ...

    def evaluate_semantic(
        self,
        query: str,
        time_range_days: int | None,
        policy: EffectivePolicy,
        *,
        stage: str = "PRE_SEMANTIC",
    ) -> PolicyEvaluationResult: ...

    def evaluate_sql_ast(
        self,
        sql: str,
        dialect: str,
        policy: EffectivePolicy,
        *,
        blacklists: list[BlacklistRule] | None = None,
        allow_ddl: bool = False,
        explain_result: QueryExplainResult | None = None,
        allowed_statements: frozenset[AllowedStatement] | None = None,
    ) -> PolicyEvaluationResult: ...
