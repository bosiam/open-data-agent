"""Core Pydantic domain models for open-data-agent (vendor-neutral, no multi-tenant bloat)."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class SourceRole(StrEnum):
    OLTP_BUSINESS = "oltp_business"
    OLAP_WAREHOUSE = "olap_warehouse"
    UPLOADED_FILE = "uploaded_file"


class AssetStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    DISABLED = "disabled"
    OFFLINE = "offline"
    ARCHIVED = "archived"


class UpdatedBySource(StrEnum):
    MANUAL = "manual"
    AGENT_DRAFT = "agent_draft"


class UserRole(StrEnum):
    USER = "user"
    ADMIN = "admin"


class IntentType(StrEnum):
    CHITCHAT = "chitchat"
    DATA_QUERY = "data_query"
    BI_DASHBOARD = "bi_dashboard"
    ETL_OR_STREAM = "etl_or_stream"
    DATA_INGESTION = "data_ingestion"
    ANOMALY_DIAGNOSIS = "anomaly_diagnosis"
    META_QA = "meta_qa"
    METRIC_CREATE = "metric_create"
    TABLE_CREATE = "table_create"


class AllowedStatement(StrEnum):
    SELECT = "SELECT"
    CREATE_TABLE = "CREATE_TABLE"
    EXPRESSION = "EXPRESSION"


class IntentClassification(BaseModel):
    intent: str
    sql_only: bool = False
    inline_chart: bool = False
    chart_type: str = "bar"
    target_dialect: str = ""
    needs_clarification: bool = False
    clarification_question: str = ""


class SopPath(StrEnum):
    PATH_A = "PATH_A"
    PATH_A_ADHOC = "PATH_A_ADHOC"
    PATH_B = "PATH_B"
    PATH_C = "PATH_C"
    DIAGNOSIS = "DIAGNOSIS"
    BLOCKED = "BLOCKED"


class ReleaseStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    ARCHIVED = "archived"


class DataSource(BaseModel):
    source_id: str
    name: str
    source_role: SourceRole
    engine_dialect: str = "sqlite"
    connection_config: dict[str, Any] = Field(default_factory=dict)
    encrypted_credentials: str | None = None
    secret_ref: str | None = None
    allow_direct_query: bool = True
    is_default: bool = False
    status: AssetStatus = AssetStatus.ACTIVE


class ColumnMeta(BaseModel):
    name: str
    data_type: str
    comment: str = ""
    nullable: bool = True


class CatalogPhysicalMirror(BaseModel):
    urn: str
    source_id: str
    engine_dialect: str = "sqlite"
    source_system: str = "builtin"
    columns: list[ColumnMeta] = Field(default_factory=list)
    partition_keys: list[str] = Field(default_factory=list)
    row_count_est: int = 0
    sample_rows: list[dict[str, Any]] = Field(default_factory=list)
    last_synced_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class CatalogBusinessOverlay(BaseModel):
    urn: str
    domain: str = "default"
    business_alias: list[str] = Field(default_factory=list)
    business_desc: str = ""
    sensitivity_overrides: dict[str, str] = Field(default_factory=dict)
    enum_dicts: dict[str, list[str]] = Field(default_factory=dict)
    referenced_columns: list[str] = Field(default_factory=list)
    owner: str = "data-team"
    updated_by_source: UpdatedBySource = UpdatedBySource.MANUAL
    drift_warning: bool = False
    status: AssetStatus = AssetStatus.ACTIVE
    version: int = 1


class MergedTableCatalog(BaseModel):
    """Read-time merged view: business overlay takes precedence over physical mirror."""

    urn: str
    source_id: str
    source_role: SourceRole = SourceRole.OLAP_WAREHOUSE
    allow_direct_query: bool = True
    engine_dialect: str
    domain: str = "default"
    business_alias: list[str] = Field(default_factory=list)
    business_desc: str = ""
    columns: list[ColumnMeta] = Field(default_factory=list)
    partition_keys: list[str] = Field(default_factory=list)
    sensitivity_overrides: dict[str, str] = Field(default_factory=dict)
    enum_dicts: dict[str, list[str]] = Field(default_factory=dict)
    sample_rows: list[dict[str, Any]] = Field(default_factory=list)
    drift_warning: bool = False


class MetricSpec(BaseModel):
    metric_id: str
    name: str
    aliases: list[str] = Field(default_factory=list)
    domain: str = "default"
    definition: str
    expression_sql: str = ""
    filter_sql: str = ""
    bound_tables: list[str] = Field(default_factory=list)
    owner: str = "data-team"
    updated_by_source: UpdatedBySource = UpdatedBySource.MANUAL
    status: AssetStatus = AssetStatus.ACTIVE
    version: int = 1


class LineageEdge(BaseModel):
    upstream_urn: str
    downstream_urn: str
    job_name: str = ""
    edge_type: str = "batch_etl"
    job_id: str = ""
    schedule_cron: str = ""
    status: str = ""


class JobSpec(BaseModel):
    job_id: str
    job_name: str
    job_type: str = "batch_etl"  # "batch_etl" | "stream_flink" | "ingestion_sync"
    source_urns: list[str] = Field(default_factory=list)
    target_urns: list[str] = Field(default_factory=list)
    schedule_cron: str = "0 2 * * *"
    external_job_ref: str = ""
    owner: str = "data-team"
    status: str = "online"


class BlacklistRule(BaseModel):
    rule_id: str
    domain: str = "default"
    target_type: str  # "table" | "column" | "sql_pattern"
    target_pattern: str
    sensitivity_level: str = "L4"
    action: str = "BLOCK_CONTEXT"  # "BLOCK_CONTEXT" | "MASK" | "DENY_EXPORT"
    status: AssetStatus = AssetStatus.ACTIVE


class RolePolicy(BaseModel):
    role_name: UserRole
    allowed_tool_groups: list[str] = Field(default_factory=list)
    can_approve_release: bool = False
    enforce_sod: bool = True
    status: AssetStatus = AssetStatus.ACTIVE


class ContextRecallRequest(BaseModel):
    canonical_query: str
    intent: IntentType = IntentType.DATA_QUERY
    domain_hint: str | None = None
    include_lineage_override: bool = False
    metric_score_threshold: float = 0.25


class ContextRecallResponse(BaseModel):
    metrics: list[MetricSpec] = Field(default_factory=list)
    tables: list[MergedTableCatalog] = Field(default_factory=list)
    lineage: list[LineageEdge] = Field(default_factory=list)
    existing_jobs: list[dict[str, Any]] = Field(default_factory=list)
    existing_dashboards: list[dict[str, Any]] = Field(default_factory=list)
    data_sources: list[DataSource] = Field(default_factory=list)
    blocked_patterns: list[str] = Field(default_factory=list)


class ReleaseBundle(BaseModel):
    bundle_id: str
    task_id: str
    thread_id: str
    domain: str = "default"
    applicant_id: str
    approver_id: str | None = None
    status: ReleaseStatus = ReleaseStatus.PENDING
    bundle_payload: dict[str, Any] = Field(default_factory=dict)
    review_comment: str = ""
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ReleaseDecision(BaseModel):
    approver_id: str
    approver_role: UserRole
    decision: str  # "approve" | "reject"
    comment: str = ""


class SqlValidationResult(BaseModel):
    is_valid: bool
    dialect: str
    normalized_sql: str = ""
    referenced_tables: list[str] = Field(default_factory=list)
    referenced_columns: list[str] = Field(default_factory=list)
    violations: list[str] = Field(default_factory=list)


class QueryExplainResult(BaseModel):
    ok: bool
    estimated_rows: int = 0
    plan_text: str = ""
    error: str = ""


class QueryExecutionResult(BaseModel):
    ok: bool
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    error: str = ""


class RuleScope(StrEnum):
    GLOBAL = "global"
    DOMAIN = "domain"
    ROLE = "role"
    DATASOURCE = "datasource"
    TABLE = "table"


class MergeStrategy(StrEnum):
    TIGHTEN_ONLY = "tighten_only"
    SPECIFIC_WINS = "specific_wins"


class PolicyAction(StrEnum):
    BLOCK = "BLOCK"
    FEEDBACK_RETRY = "FEEDBACK_RETRY"
    AUTO_REWRITE = "AUTO_REWRITE"
    WARN = "WARN"


class PolicyStage(StrEnum):
    PRE_SEMANTIC = "PRE_SEMANTIC"
    PRE_TABLE = "PRE_TABLE"
    POST_AST = "POST_AST"


class GovernanceRule(BaseModel):
    rule_id: str
    scope: RuleScope = RuleScope.GLOBAL
    target: str = "*"
    enabled: bool = True
    merge_strategy: MergeStrategy = MergeStrategy.SPECIFIC_WINS
    constraints: dict[str, Any] = Field(default_factory=dict)
    actions: dict[str, PolicyAction] = Field(default_factory=dict)


class EffectivePolicy(BaseModel):
    max_time_range_days: int | None = 365
    max_join_tables: int | None = 4
    max_subquery_depth: int | None = 3
    default_limit: int | None = 100
    max_limit: int | None = 5000
    max_estimated_rows: int | None = None
    forbid_select_star: bool = True
    forbid_cartesian_join: bool = True
    require_partition_filter: bool = False
    partition_columns: list[str] = Field(default_factory=lambda: ["dt"])
    forbid_oltp_direct_query: bool = True
    blocked_table_patterns: list[str] = Field(default_factory=list)
    blocked_column_patterns: list[str] = Field(default_factory=list)
    actions: dict[str, PolicyAction] = Field(default_factory=dict)
    applied_rule_ids: list[str] = Field(default_factory=list)


class PolicyViolation(BaseModel):
    rule_id: str
    constraint_key: str
    stage: PolicyStage
    action: PolicyAction
    message: str
    suggestion: str = ""


class PolicyEvaluationResult(BaseModel):
    passed: bool
    action: PolicyAction | None = None
    normalized_sql: str = ""
    violations: list[PolicyViolation] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    applied_rule_ids: list[str] = Field(default_factory=list)
