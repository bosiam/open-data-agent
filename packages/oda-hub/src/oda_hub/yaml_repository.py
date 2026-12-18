"""YAML file-backed HubRepository for MVP v0.1 (zero DB/vector-DB dependencies)."""

from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import Any

import yaml
from oda_core.models import (
    AssetStatus,
    BlacklistRule,
    CatalogBusinessOverlay,
    CatalogPhysicalMirror,
    DataSource,
    GovernanceRule,
    JobSpec,
    LineageEdge,
    MergedTableCatalog,
    MetricSpec,
    ReleaseBundle,
    RolePolicy,
    SourceRole,
    UpdatedBySource,
)
from oda_core.policy import derive_blacklist_rules


class YamlFileHubRepository:
    """MVP file-backed repository under data_pool/*.yaml with drafts/ isolation."""

    def __init__(self, data_pool_dir: str | Path) -> None:
        self.root = Path(data_pool_dir)
        self.drafts_dir = self.root / "drafts"
        self.root.mkdir(parents=True, exist_ok=True)
        self.drafts_dir.mkdir(parents=True, exist_ok=True)

    def _read_yaml_list(self, filename: str) -> list[dict[str, Any]]:
        path = self.root / filename
        if not path.exists():
            return []
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []

    def _write_yaml(self, path: Path, payload: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )

    def list_data_sources(self) -> list[DataSource]:
        return [
            DataSource.model_validate(item) for item in self._read_yaml_list("data_sources.yaml")
        ]

    def list_physical_mirrors(self) -> list[CatalogPhysicalMirror]:
        return [
            CatalogPhysicalMirror.model_validate(item)
            for item in self._read_yaml_list("catalog_mirrors.yaml")
        ]

    def list_business_overlays(self) -> list[CatalogBusinessOverlay]:
        return [
            CatalogBusinessOverlay.model_validate(item)
            for item in self._read_yaml_list("catalog_overlays.yaml")
        ]

    def list_merged_catalog(self) -> list[MergedTableCatalog]:
        sources = {ds.source_id: ds for ds in self.list_data_sources()}
        overlays = {ov.urn: ov for ov in self.list_business_overlays()}
        merged: list[MergedTableCatalog] = []
        for mirror in self.list_physical_mirrors():
            ov = overlays.get(mirror.urn)
            if ov and ov.status != AssetStatus.ACTIVE:
                continue
            ds = sources.get(mirror.source_id)
            merged.append(
                MergedTableCatalog(
                    urn=mirror.urn,
                    source_id=mirror.source_id,
                    source_role=ds.source_role if ds else SourceRole.OLAP_WAREHOUSE,
                    allow_direct_query=ds.allow_direct_query if ds else True,
                    engine_dialect=mirror.engine_dialect,
                    domain=ov.domain if ov else "default",
                    business_alias=ov.business_alias if ov else [],
                    business_desc=ov.business_desc if ov else "",
                    columns=mirror.columns,
                    partition_keys=mirror.partition_keys,
                    sensitivity_overrides=ov.sensitivity_overrides if ov else {},
                    enum_dicts=ov.enum_dicts if ov else {},
                    sample_rows=mirror.sample_rows,
                    drift_warning=ov.drift_warning if ov else False,
                )
            )
        return merged

    def list_metrics(self, active_only: bool = True) -> list[MetricSpec]:
        metrics = [MetricSpec.model_validate(item) for item in self._read_yaml_list("metrics.yaml")]
        if active_only:
            return [m for m in metrics if m.status == AssetStatus.ACTIVE]
        return metrics

    def list_lineage(self) -> list[LineageEdge]:
        return [LineageEdge.model_validate(item) for item in self._read_yaml_list("lineage.yaml")]

    def list_jobs(self) -> list[JobSpec]:
        return [JobSpec.model_validate(item) for item in self._read_yaml_list("jobs.yaml")]

    def register_data_source(self, source: DataSource) -> DataSource:
        sources = [s for s in self.list_data_sources() if s.source_id != source.source_id]
        sources.append(source)
        self._write_yaml(
            self.root / "data_sources.yaml",
            [s.model_dump(mode="json") for s in sources],
        )
        return source

    def add_lineage_edge(self, edge: LineageEdge) -> LineageEdge:
        edges = [
            e
            for e in self.list_lineage()
            if not (e.upstream_urn == edge.upstream_urn and e.downstream_urn == edge.downstream_urn)
        ]
        edges.append(edge)
        self._write_yaml(
            self.root / "lineage.yaml",
            [e.model_dump(mode="json") for e in edges],
        )
        return edge

    def register_job(self, job: JobSpec) -> JobSpec:
        jobs = [j for j in self.list_jobs() if j.job_id != job.job_id]
        jobs.append(job)
        self._write_yaml(
            self.root / "jobs.yaml",
            [j.model_dump(mode="json") for j in jobs],
        )
        return job

    def list_governance_rules(self, active_only: bool = True) -> list[GovernanceRule]:
        path = self.root / "governance_rules.yaml"
        if not path.exists():
            return []
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        items: list[dict[str, Any]] = []
        if isinstance(raw, dict) and isinstance(raw.get("rules"), list):
            items = [i for i in raw["rules"] if isinstance(i, dict)]
        elif isinstance(raw, list):
            items = [i for i in raw if isinstance(i, dict)]
        rules = [GovernanceRule.model_validate(item) for item in items if item.get("rule_id")]
        return [r for r in rules if r.enabled] if active_only else rules

    def list_blacklists(self, active_only: bool = True) -> list[BlacklistRule]:
        return derive_blacklist_rules(self.list_governance_rules(active_only=active_only))

    def list_role_policies(self) -> list[RolePolicy]:
        path = self.root / "roles.yaml"
        if not path.exists():
            return []
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        return [RolePolicy.model_validate(item) for item in raw]

    def sync_physical_mirror(self, mirror: CatalogPhysicalMirror) -> CatalogBusinessOverlay | None:
        """Upsert physical mirror ONLY; set drift_warning if a referenced column was dropped."""
        mirrors = self.list_physical_mirrors()
        updated_mirrors = [m for m in mirrors if m.urn != mirror.urn]
        updated_mirrors.append(mirror)
        self._write_yaml(
            self.root / "catalog_mirrors.yaml",
            [m.model_dump(mode="json") for m in updated_mirrors],
        )

        overlays = self.list_business_overlays()
        physical_col_names = {c.name for c in mirror.columns}
        affected_overlay: CatalogBusinessOverlay | None = None
        for idx, ov in enumerate(overlays):
            if ov.urn == mirror.urn:
                missing = [c for c in ov.referenced_columns if c not in physical_col_names]
                if missing:
                    ov = ov.model_copy(update={"drift_warning": True})
                    overlays[idx] = ov
                    self._write_yaml(
                        self.root / "catalog_overlays.yaml",
                        [o.model_dump(mode="json") for o in overlays],
                    )
                affected_overlay = ov
                break
        return affected_overlay

    def save_metric_draft(self, metric: MetricSpec) -> str:
        """Write agent metric draft into drafts/ without overwriting manual metrics.yaml."""
        draft = metric.model_copy(
            update={
                "status": AssetStatus.DRAFT,
                "updated_by_source": UpdatedBySource.AGENT_DRAFT,
            }
        )
        draft_path = self.drafts_dir / f"metric_{draft.metric_id}.yaml"
        self._write_yaml(draft_path, draft.model_dump(mode="json"))
        return str(draft_path)

    def promote_metric_draft(self, draft_path: str) -> MetricSpec | None:
        """Insert-only promotion with exact case-insensitive conflict check & idempotent replay."""
        path = Path(draft_path)
        if not path.exists():
            return None
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not data:
            return None
        metric = MetricSpec.model_validate(data).model_copy(
            update={"status": AssetStatus.ACTIVE}
        )
        all_metrics = self.list_metrics(active_only=False)
        active = [m for m in all_metrics if m.status == AssetStatus.ACTIVE]

        norm_id = metric.metric_id.strip().lower()
        norm_name = metric.name.strip().lower()
        norm_expr = metric.expression_sql.replace(" ", "").lower()
        norm_filter = metric.filter_sql.replace(" ", "").lower()
        incoming_terms = {norm_name, *(a.strip().lower() for a in metric.aliases if a.strip())}

        for existing in active:
            ex_id = existing.metric_id.strip().lower()
            ex_name = existing.name.strip().lower()
            ex_expr = existing.expression_sql.replace(" ", "").lower()
            ex_filter = existing.filter_sql.replace(" ", "").lower()
            if ex_id == norm_id and ex_expr == norm_expr and ex_filter == norm_filter:
                return existing
            if ex_id == norm_id:
                raise ValueError(
                    "DUPLICATE_METRIC_EXISTS (id conflict): "
                    f"metric_id '{metric.metric_id}' already exists."
                )
            if ex_name == norm_name:
                raise ValueError(
                    "DUPLICATE_METRIC_EXISTS (name conflict): "
                    f"metric name '{metric.name}' already exists."
                )
            ex_terms = {ex_name, *(a.strip().lower() for a in existing.aliases if a.strip())}
            overlap = incoming_terms & ex_terms
            if overlap:
                raise ValueError(
                    f"DUPLICATE_METRIC_EXISTS (alias conflict): {sorted(overlap)} "
                    f"collides with '{existing.metric_id}'."
                )

        all_metrics.append(metric)
        self._write_yaml(
            self.root / "metrics.yaml",
            [m.model_dump(mode="json") for m in all_metrics],
        )
        return metric

    def disable_metric(self, metric_id: str) -> MetricSpec:
        """Soft-disable a metric (No Physical Delete)."""
        metrics = self.list_metrics(active_only=False)
        for idx, metric in enumerate(metrics):
            if metric.metric_id == metric_id:
                disabled = metric.model_copy(
                    update={"status": AssetStatus.DISABLED, "version": metric.version + 1}
                )
                metrics[idx] = disabled
                self._write_yaml(
                    self.root / "metrics.yaml",
                    [m.model_dump(mode="json") for m in metrics],
                )
                return disabled
        raise KeyError(f"Metric not found: {metric_id}")

    def save_release_bundle(self, bundle: ReleaseBundle) -> ReleaseBundle:
        bundle_path = self.drafts_dir / f"release_{bundle.bundle_id}.yaml"
        self._write_yaml(bundle_path, bundle.model_dump(mode="json"))
        return bundle

    def get_release_bundle(self, bundle_id: str) -> ReleaseBundle | None:
        bundle_path = self.drafts_dir / f"release_{bundle_id}.yaml"
        if not bundle_path.exists():
            return None
        data = yaml.safe_load(bundle_path.read_text(encoding="utf-8"))
        return ReleaseBundle.model_validate(data)

    def list_release_bundles(self) -> list[ReleaseBundle]:
        bundles: list[ReleaseBundle] = []
        for path in sorted(self.drafts_dir.glob("release_*.yaml")):
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            if data:
                bundles.append(ReleaseBundle.model_validate(data))
        return bundles

    @staticmethod
    def is_table_blacklisted(urn: str, rules: list[BlacklistRule]) -> bool:
        return any(
            rule.target_type == "table"
            and rule.action == "BLOCK_CONTEXT"
            and fnmatch.fnmatch(urn.lower(), rule.target_pattern.lower())
            for rule in rules
        )
