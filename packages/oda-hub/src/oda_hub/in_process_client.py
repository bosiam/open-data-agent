"""In-process HubClient implementation (MVP Modular Monolith boundary)."""

from __future__ import annotations

import fnmatch

from oda_core.models import (
    BlacklistRule,
    CatalogBusinessOverlay,
    CatalogPhysicalMirror,
    ContextRecallRequest,
    ContextRecallResponse,
    DataSource,
    GovernanceRule,
    IntentType,
    JobSpec,
    LineageEdge,
    MergedTableCatalog,
    MetricSpec,
    ReleaseBundle,
    ReleaseDecision,
    ReleaseStatus,
    UserRole,
)

from oda_hub.retriever import HybridRrfRetriever
from oda_hub.yaml_repository import YamlFileHubRepository


class PermissionDeniedError(Exception):
    """Raised when a role or SoD check fails (maps to HTTP 403)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class InProcessHubClient:
    """In-process HubClient; swappable with HttpHubClient without agent changes."""

    def __init__(
        self,
        repo: YamlFileHubRepository,
        retriever: HybridRrfRetriever | None = None,
    ) -> None:
        self._repo = repo
        self._retriever = retriever or HybridRrfRetriever()

    def recall_context(self, request: ContextRecallRequest) -> ContextRecallResponse:
        if request.intent == IntentType.CHITCHAT:
            return ContextRecallResponse()
        if request.intent == IntentType.META_QA:
            return self._recall_meta_qa(request)

        query_lower = request.canonical_query.lower()
        blacklists = self._repo.list_blacklists(active_only=True)
        blocked_patterns = [r.target_pattern for r in blacklists]

        # 1. Lightweight parallel metric matching + threshold filter (data/BI/ETL/anomaly)
        matched_metrics: list[MetricSpec] = []
        if request.intent in (
            IntentType.DATA_QUERY,
            IntentType.BI_DASHBOARD,
            IntentType.ETL_OR_STREAM,
            IntentType.ANOMALY_DIAGNOSIS,
            IntentType.META_QA,
            IntentType.METRIC_CREATE,
        ):
            for metric in self._repo.list_metrics(active_only=True):
                keywords = [metric.metric_id, metric.name, *metric.aliases]
                if any(kw.lower() in query_lower for kw in keywords if kw):
                    matched_metrics.append(metric)

        # 2. Catalog recall (exclude blacklisted tables + strip blacklisted columns & sample fields)
        col_rules = [r for r in blacklists if r.target_type == "column"]
        all_tables = [
            self._sanitize_table(tbl, col_rules)
            for tbl in self._repo.list_merged_catalog()
            if not self._repo.is_table_blacklisted(tbl.urn, blacklists)
        ]
        bound_urns = {urn for m in matched_metrics for urn in m.bound_tables}

        selected_tables = []
        if bound_urns:
            selected_tables = [t for t in all_tables if t.urn in bound_urns]
        if not selected_tables:
            selected_tables = self._retriever.search_tables(
                request.canonical_query,
                all_tables,
                top_k=5,
                domain_hint=request.domain_hint,
            )
            if not selected_tables and len(all_tables) <= 5:
                selected_tables = all_tables

        # 3. Intent-gated heavy metadata (unified lineage projected from jobs + non-job edges)
        lineage: list[LineageEdge] = []
        existing_jobs = []
        if request.include_lineage_override or request.intent in (
            IntentType.ETL_OR_STREAM,
            IntentType.DATA_INGESTION,
            IntentType.ANOMALY_DIAGNOSIS,
            IntentType.META_QA,
        ):
            selected_urns = {t.urn for t in selected_tables}
            all_jobs = self._repo.list_jobs()
            unified_edges = self._merge_unified_lineage(self._repo.list_lineage(), all_jobs)
            lineage = [
                edge
                for edge in unified_edges
                if not selected_urns
                or edge.upstream_urn in selected_urns
                or edge.downstream_urn in selected_urns
            ]
            existing_jobs = [
                job.model_dump(mode="json")
                for job in all_jobs
                if not selected_urns
                or any(u in selected_urns for u in (*job.source_urns, *job.target_urns))
            ]

        return ContextRecallResponse(
            metrics=matched_metrics,
            tables=selected_tables,
            lineage=lineage,
            existing_jobs=existing_jobs,
            blocked_patterns=blocked_patterns,
        )

    def _recall_meta_qa(self, request: ContextRecallRequest) -> ContextRecallResponse:
        """Recall catalog inventory or focused entity metadata for META_QA queries."""
        query_lower = request.canonical_query.lower()
        blacklists = self._repo.list_blacklists(active_only=True)
        blocked_patterns = [r.target_pattern for r in blacklists]
        col_rules = [r for r in blacklists if r.target_type == "column"]

        all_metrics = self._repo.list_metrics(active_only=True)
        matched_metrics = [
            m
            for m in all_metrics
            if any(
                kw.lower() in query_lower
                for kw in (m.metric_id, m.name, *m.aliases)
                if kw
            )
        ]

        all_tables = [
            self._sanitize_table(tbl, col_rules)
            for tbl in self._repo.list_merged_catalog()
            if not self._repo.is_table_blacklisted(tbl.urn, blacklists)
        ]
        matched_tables = [
            t
            for t in all_tables
            if t.urn.split(".")[-1].lower() in query_lower or t.urn.lower() in query_lower
        ]

        is_inventory = any(
            kw in query_lower
            for kw in ("有哪些", "多少个", "所有", "全部", "列表", "清单", "目录", "盘点")
        )
        metrics_out = all_metrics if (is_inventory or not matched_metrics) else matched_metrics
        tables_out = all_tables if (is_inventory or not matched_tables) else matched_tables

        all_jobs = self._repo.list_jobs()
        unified_edges = [
            e
            for e in self._merge_unified_lineage(self._repo.list_lineage(), all_jobs)
            if not self._repo.is_table_blacklisted(e.upstream_urn, blacklists)
            and not self._repo.is_table_blacklisted(e.downstream_urn, blacklists)
        ]

        def _sanitize_job(job: JobSpec) -> dict[str, object]:
            dumped = job.model_dump(mode="json")
            dumped["source_urns"] = [
                u for u in job.source_urns if not self._repo.is_table_blacklisted(u, blacklists)
            ]
            dumped["target_urns"] = [
                u for u in job.target_urns if not self._repo.is_table_blacklisted(u, blacklists)
            ]
            return dumped

        if is_inventory or not matched_tables:
            lineage_out = unified_edges
            jobs_out = [_sanitize_job(j) for j in all_jobs]
        else:
            focus_urns = {t.urn for t in matched_tables}
            lineage_out = [
                e
                for e in unified_edges
                if e.upstream_urn in focus_urns or e.downstream_urn in focus_urns
            ]
            jobs_out = [
                _sanitize_job(j)
                for j in all_jobs
                if any(u in focus_urns for u in (*j.source_urns, *j.target_urns))
            ]

        return ContextRecallResponse(
            metrics=metrics_out,
            tables=tables_out,
            lineage=lineage_out,
            existing_jobs=jobs_out,
            data_sources=self._repo.list_data_sources(),
            blocked_patterns=blocked_patterns,
        )

    def find_data_source(self, host: str, port: int) -> DataSource | None:
        for ds in self._repo.list_data_sources():
            cfg = ds.connection_config
            if str(cfg.get("host", "")) == host and int(cfg.get("port", 0) or 0) == port:
                return ds
        return None

    def list_data_sources(self) -> list[DataSource]:
        return self._repo.list_data_sources()

    def register_data_source(self, source: DataSource) -> DataSource:
        return self._repo.register_data_source(source)

    def sync_physical_mirror(self, mirror: CatalogPhysicalMirror) -> CatalogBusinessOverlay | None:
        return self._repo.sync_physical_mirror(mirror)

    def add_lineage_edge(self, edge: LineageEdge) -> LineageEdge:
        return self._repo.add_lineage_edge(edge)

    def register_job(self, job: JobSpec) -> JobSpec:
        return self._repo.register_job(job)

    def list_blacklists(self) -> list[BlacklistRule]:
        return self._repo.list_blacklists(active_only=True)

    @staticmethod
    def _sanitize_table(
        tbl: MergedTableCatalog, col_rules: list[BlacklistRule]
    ) -> MergedTableCatalog:
        blocked_names: set[str] = set()
        safe_cols = []
        overrides = tbl.sensitivity_overrides or {}
        for col in tbl.columns:
            lvl = str(overrides.get(col.name, "")).upper()
            is_sensitive_override = lvl in ("L3", "L4")
            is_blacklisted = any(
                fnmatch.fnmatch(f"*.{col.name}".lower(), r.target_pattern.lower())
                or fnmatch.fnmatch(f"{tbl.urn}.{col.name}".lower(), r.target_pattern.lower())
                for r in col_rules
            )
            if is_sensitive_override or is_blacklisted:
                blocked_names.add(col.name)
            else:
                safe_cols.append(col)
        if not blocked_names:
            return tbl
        safe_samples = [
            {k: v for k, v in row.items() if k not in blocked_names}
            for row in tbl.sample_rows
        ]
        return tbl.model_copy(update={"columns": safe_cols, "sample_rows": safe_samples})

    @staticmethod
    def _merge_unified_lineage(
        static_edges: list[LineageEdge], jobs: list[JobSpec]
    ) -> list[LineageEdge]:
        """Project JobSpec source->target pairs into unified LineageEdge view (deduped)."""
        merged: dict[tuple[str, str], LineageEdge] = {}
        for edge in static_edges:
            merged[(edge.upstream_urn, edge.downstream_urn)] = edge
        for job in jobs:
            for src in job.source_urns:
                for dst in job.target_urns:
                    merged[(src, dst)] = LineageEdge(
                        upstream_urn=src,
                        downstream_urn=dst,
                        job_name=job.job_name,
                        edge_type=job.job_type,
                        job_id=job.job_id,
                        schedule_cron=job.schedule_cron,
                        status=job.status,
                    )
        return list(merged.values())

    def list_governance_rules(self, active_only: bool = True) -> list[GovernanceRule]:
        return self._repo.list_governance_rules(active_only=active_only)

    def list_metrics(self, active_only: bool = True) -> list[MetricSpec]:
        return self._repo.list_metrics(active_only=active_only)

    def list_physical_mirrors(self) -> list[CatalogPhysicalMirror]:
        return self._repo.list_physical_mirrors()

    def upsert_metric_draft(self, metric: MetricSpec) -> str:
        return self._repo.save_metric_draft(metric)

    def promote_metric_draft(self, draft_path: str) -> MetricSpec | None:
        return self._repo.promote_metric_draft(draft_path)

    def submit_release_bundle(self, bundle: ReleaseBundle) -> ReleaseBundle:
        return self._repo.save_release_bundle(bundle)

    def decide_release(self, bundle_id: str, decision: ReleaseDecision) -> ReleaseBundle:
        bundle = self._repo.get_release_bundle(bundle_id)
        if bundle is None:
            raise KeyError(f"ReleaseBundle not found: {bundle_id}")

        if decision.approver_role != UserRole.ADMIN:
            raise PermissionDeniedError("ROLE_FORBIDDEN", "Only Admin/Owner can approve releases.")

        # Check configurable SoD flag from roles.yaml (defaults to True for production safety)
        enforce_sod = True
        for role in self._repo.list_role_policies():
            if role.role_name == UserRole.ADMIN:
                enforce_sod = role.enforce_sod
                break

        if enforce_sod and decision.approver_id == bundle.applicant_id:
            raise PermissionDeniedError(
                "SOD_VIOLATION",
                "Separation of Duties violation: approver cannot be the same as applicant.",
            )

        new_status = (
            ReleaseStatus.APPROVED if decision.decision == "approve" else ReleaseStatus.REJECTED
        )
        updated = bundle.model_copy(
            update={
                "status": new_status,
                "approver_id": decision.approver_id,
                "review_comment": decision.comment,
            }
        )
        return self._repo.save_release_bundle(updated)
