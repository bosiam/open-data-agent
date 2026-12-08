"""In-process HubClient implementation (MVP Modular Monolith boundary)."""

from __future__ import annotations

from oda_core.models import (
    BlacklistRule,
    CatalogBusinessOverlay,
    CatalogPhysicalMirror,
    ContextRecallRequest,
    ContextRecallResponse,
    DataSource,
    IntentType,
    JobSpec,
    LineageEdge,
    MetricSpec,
    ReleaseBundle,
    ReleaseDecision,
    ReleaseStatus,
    UserRole,
)

from oda_hub.yaml_repository import YamlFileHubRepository


class PermissionDeniedError(Exception):
    """Raised when a role or SoD check fails (maps to HTTP 403)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class InProcessHubClient:
    """In-process HubClient; swappable with HttpHubClient without agent changes."""

    def __init__(self, repo: YamlFileHubRepository) -> None:
        self._repo = repo

    def recall_context(self, request: ContextRecallRequest) -> ContextRecallResponse:
        if request.intent == IntentType.CHITCHAT:
            return ContextRecallResponse()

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
        ):
            for metric in self._repo.list_metrics(active_only=True):
                keywords = [metric.metric_id, metric.name, *metric.aliases]
                if any(kw.lower() in query_lower for kw in keywords if kw):
                    matched_metrics.append(metric)

        # 2. Catalog recall (exclude blacklisted tables; prioritize metric-bound tables)
        all_tables = [
            tbl
            for tbl in self._repo.list_merged_catalog()
            if not self._repo.is_table_blacklisted(tbl.urn, blacklists)
        ]
        bound_urns = {urn for m in matched_metrics for urn in m.bound_tables}

        selected_tables = []
        if bound_urns:
            selected_tables = [t for t in all_tables if t.urn in bound_urns]
        if not selected_tables:
            for tbl in all_tables:
                haystack = " ".join([tbl.urn, tbl.business_desc, *tbl.business_alias]).lower()
                if any(token in haystack for token in query_lower.split() if len(token) >= 2) or (
                    request.domain_hint and tbl.domain == request.domain_hint
                ):
                    selected_tables.append(tbl)
            if not selected_tables and len(all_tables) <= 5:
                selected_tables = all_tables

        # 3. Intent-gated heavy metadata (lineage / jobs / dashboards)
        lineage = []
        existing_jobs = []
        if request.include_lineage_override or request.intent in (
            IntentType.ETL_OR_STREAM,
            IntentType.DATA_INGESTION,
            IntentType.ANOMALY_DIAGNOSIS,
            IntentType.META_QA,
        ):
            selected_urns = {t.urn for t in selected_tables}
            lineage = [
                edge
                for edge in self._repo.list_lineage()
                if not selected_urns
                or edge.upstream_urn in selected_urns
                or edge.downstream_urn in selected_urns
            ]
            existing_jobs = [
                job.model_dump(mode="json")
                for job in self._repo.list_jobs()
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

    def find_data_source(self, host: str, port: int) -> DataSource | None:
        for ds in self._repo.list_data_sources():
            cfg = ds.connection_config
            if str(cfg.get("host", "")) == host and int(cfg.get("port", 0) or 0) == port:
                return ds
        return None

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

    def upsert_metric_draft(self, metric: MetricSpec) -> str:
        return self._repo.save_metric_draft(metric)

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
