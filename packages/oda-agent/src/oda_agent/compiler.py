"""Metadata-driven deterministic SQL compiler, enum resolver, and inline chart builder.

Strict invariant: ZERO hardcoded business table names, metric IDs, or domain enum literals.
All schema, metric expressions, filter clauses, and enum values come dynamically from oda-hub.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

DIALECT_HINTS: dict[str, str] = {
    "sqlite": "Use bare table names without schema prefix; standard ANSI aggregate functions.",
    "mysql": "Use backticks for identifiers; DATE_SUB(CURDATE(), INTERVAL N DAY) for dates.",
    "clickhouse": "Use MergeTree engines, toDate()/today() for dates, and FINAL to deduplicate.",
    "hive": "Filter explicitly on partition columns (e.g. dt); use date_sub(current_date(), N).",
    "spark": "Filter explicitly on partition columns; prefer ANSI SQL window functions.",
    "trino": "Use double quotes for identifiers and approx_distinct() for large cardinalities.",
    "starrocks": "Prefer aggregate/duplicate key tables and MySQL-compatible date functions.",
    "flink": "Specify watermark/event-time attributes for windowed streaming aggregations.",
}

_NUMERIC_TYPES = ("INT", "BIGINT", "DECIMAL", "NUMERIC", "FLOAT", "DOUBLE", "REAL")
_GT_NUM_RE = re.compile(r"(?:大于|超过|>)\s*(\d+(?:\.\d+)?)")
_LT_NUM_RE = re.compile(r"(?:小于|低于|<)\s*(\d+(?:\.\d+)?)")


def get_dialect_hints(dialect: str) -> str:
    return DIALECT_HINTS.get(dialect.lower(), DIALECT_HINTS["sqlite"])


def resolve_enum_followup(
    raw_query: str, last_canonical: str, tables: list[dict[str, Any]]
) -> str | None:
    """Resolve short follow-up queries by swapping matched enum values from catalog metadata."""
    for tbl in tables:
        for values in tbl.get("enum_dicts", {}).values():
            if not isinstance(values, list) or len(values) < 2:
                continue
            new_val = next((v for v in values if v in raw_query), None)
            old_val = next((v for v in values if v in last_canonical), None)
            if new_val and old_val and new_val != old_val:
                return last_canonical.replace(old_val, new_val)
    return None


def _pick_columns(table: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    """Classify table columns into (date_cols, dim_cols, measure_cols) from metadata."""
    date_cols: list[str] = []
    dim_cols: list[str] = []
    measure_cols: list[str] = []
    for col in table.get("columns", []):
        name = str(col.get("name", ""))
        dtype = str(col.get("data_type", "")).upper()
        if not name:
            continue
        is_numeric = any(nt in dtype for nt in _NUMERIC_TYPES)
        if name in ("dt", "ds", "date", "stat_date") or "DATE" in dtype:
            date_cols.append(name)
        elif is_numeric and not name.endswith("_id") and not name.startswith("is_"):
            measure_cols.append(name)
        elif not name.endswith("_id") and not name.startswith("is_"):
            dim_cols.append(name)
    return date_cols, dim_cols, measure_cols


def _extract_query_predicates(query: str, table: dict[str, Any]) -> list[str]:
    """Extract deterministic WHERE predicates from enum_dicts and numeric thresholds."""
    predicates: list[str] = []
    for col_name, values in table.get("enum_dicts", {}).items():
        if not isinstance(values, list):
            continue
        matched = next((v for v in values if v in query), None)
        if matched:
            safe_val = matched.replace("'", "''")
            predicates.append(f"{col_name} = '{safe_val}'")

    date_cols, _, measure_cols = _pick_columns(table)
    if date_cols and table.get("partition_keys"):
        predicates.append(f"{date_cols[0]} IS NOT NULL")
    if measure_cols:
        target_col = measure_cols[0]
        gt_m = _GT_NUM_RE.search(query)
        lt_m = _LT_NUM_RE.search(query)
        if gt_m:
            predicates.append(f"{target_col} > {gt_m.group(1)}")
        if lt_m:
            predicates.append(f"{target_col} < {lt_m.group(1)}")
    return predicates


def compile_metric_sql(
    canonical_query: str,
    metrics: list[dict[str, Any]],
    tables: list[dict[str, Any]],
) -> str:
    """Compile read-only SQL purely from recalled MetricSpec & MergedTableCatalog metadata."""
    table_by_urn = {t["urn"]: t for t in tables}

    if metrics:
        metric = metrics[0]
        bound_urns = metric.get("bound_tables", [])
        table = next((table_by_urn[u] for u in bound_urns if u in table_by_urn), None)
        if table is None and tables:
            table = tables[0]
        if table is None and bound_urns:
            bare_name = bound_urns[0].split(".")[-1]
            expr = metric.get("expression_sql") or "COUNT(*)"
            return f"SELECT {expr} AS metric_val FROM {bare_name}"  # noqa: S608

        if table is not None:
            bare_name = table["urn"].split(".")[-1]
            expr_sql = (metric.get("expression_sql") or "").strip()
            filter_sql = (metric.get("filter_sql") or "").strip()
            date_cols, dim_cols, measure_cols = _pick_columns(table)
            extra_preds = _extract_query_predicates(canonical_query, table)
            where_parts = ([filter_sql] if filter_sql else []) + extra_preds
            where_clause = f" WHERE {' AND '.join(where_parts)}" if where_parts else ""

            # Aggregate metric (has expression_sql)
            if expr_sql:
                alias = f"total_{metric['metric_id']}"
                # Prefer categorical dims unless query asks for daily trend
                use_dims = [c for c in dim_cols if c not in ("status",)]
                is_daily = any(kw in canonical_query for kw in ("每天", "按天", "趋势", "每日"))
                if use_dims and not is_daily:
                    group_cols = use_dims[:2]
                    order_clause = f" ORDER BY {alias} DESC"
                elif date_cols:
                    group_cols = [date_cols[0]]
                    order_clause = f" ORDER BY {date_cols[0]}"
                else:
                    group_cols = []
                    order_clause = ""
                if group_cols:
                    cols_str = ", ".join(group_cols)
                    return (
                        f"SELECT {cols_str}, {expr_sql} AS {alias} "  # noqa: S608
                        f"FROM {bare_name}{where_clause} GROUP BY {cols_str}{order_clause}"
                    )
                return f"SELECT {expr_sql} AS {alias} FROM {bare_name}{where_clause}"  # noqa: S608

            # Detail / filter-only metric (no expression_sql)
            select_cols = [
                c["name"]
                for c in table.get("columns", [])
                if not str(c["name"]).startswith("is_") and str(c["name"]) != "status"
            ][:5] or ["*"]
            return f"SELECT {', '.join(select_cols)} FROM {bare_name}{where_clause}"  # noqa: S608

    # Fallback when no registered metric matched: compile from first recalled table metadata
    if tables:
        table = tables[0]
        bare_name = table["urn"].split(".")[-1]
        date_cols, dim_cols, measure_cols = _pick_columns(table)
        group_col = date_cols[0] if date_cols else (dim_cols[0] if dim_cols else "")
        measure_col = measure_cols[0] if measure_cols else ""
        if group_col and measure_col:
            return (
                f"SELECT {group_col}, SUM({measure_col}) AS total_{measure_col} "  # noqa: S608
                f"FROM {bare_name} GROUP BY {group_col} ORDER BY {group_col}"
            )
        return f"SELECT * FROM {bare_name}"  # noqa: S608

    return "SELECT 1 AS ok"


def draft_metric_spec_fields(
    canonical_query: str,
    domain: str,
    feedback: str,
    tables: list[dict[str, Any]],
) -> dict[str, Any]:
    """Derive generic draft MetricSpec fields purely from query + recalled catalog metadata."""
    slug_hash = hashlib.sha1(canonical_query.encode("utf-8"), usedforsecurity=False).hexdigest()[:6]
    metric_id = f"custom_metric_{slug_hash}"
    bound_urn = tables[0]["urn"] if tables else f"{domain}.custom_source_table"
    _, _, measure_cols = _pick_columns(tables[0]) if tables else ([], [], [])
    measure = measure_cols[0] if measure_cols else "amount"
    expr = (
        f"SUM({measure}) / NULLIF(COUNT(*), 0)"
        if ("金额" in feedback or "GMV" in feedback or "amount" in feedback.lower())
        else f"COUNT(DISTINCT {measure}) / NULLIF(COUNT(*), 0)"
    )
    aliases: list[str] = []
    for match in re.findall(r"[\u4e00-\u9fff]{2}率", canonical_query):
        if match not in aliases:
            aliases.append(match)
    for match in re.findall(r"[a-zA-Z_]+_rate", canonical_query, flags=re.IGNORECASE):
        if match not in aliases:
            aliases.append(match)
    return {
        "metric_id": metric_id,
        "name": aliases[0] if aliases else metric_id,
        "aliases": aliases,
        "domain": domain,
        "definition": f"Draft metric for: {canonical_query}",
        "expression_sql": expr,
        "bound_tables": [bound_urn],
    }


def draft_ddl_and_query_from_tables(
    tables: list[dict[str, Any]], feedback: str = ""
) -> tuple[str, str]:
    """Generate target aggregation DDL + verification SELECT from recalled table metadata."""
    if not tables:
        return (
            "CREATE TABLE ads_custom_summary AS SELECT 1 AS metric_val",
            "SELECT 1 AS metric_val",
        )
    table = tables[0]
    bare_name = table["urn"].split(".")[-1]
    date_cols, dim_cols, measure_cols = _pick_columns(table)
    group_cols: list[str] = []
    if date_cols:
        group_cols.append(date_cols[0])
    if dim_cols:
        group_cols.append(dim_cols[0])
    measure = measure_cols[0] if measure_cols else ""
    agg_expr = f"SUM({measure}) AS total_{measure}" if measure else "COUNT(*) AS row_cnt"

    where_part = f" WHERE {date_cols[0]} IS NOT NULL" if date_cols else ""
    if group_cols:
        g_str = ", ".join(group_cols)
        select_sql = (
            f"SELECT {g_str}, {agg_expr} FROM {bare_name}{where_part} GROUP BY {g_str}"  # noqa: S608
        )
    else:
        select_sql = f"SELECT {agg_expr} FROM {bare_name}{where_part}"  # noqa: S608

    target_tbl = f"ads_{bare_name}_agg"
    comment = " /* PARTITION BY dt */" if "分区" in feedback else ""
    ddl = f"CREATE TABLE {target_tbl} AS {select_sql}{comment}"
    return ddl, select_sql


def build_inline_chart_spec(
    rows: list[dict[str, Any]],
    columns: list[str],
    chart_type: str,
    title: str,
) -> dict[str, Any]:
    """Build a lightweight ECharts spec directly from query rows (zero external BI)."""
    x_field = columns[0] if columns else "x"
    y_field = columns[-1] if len(columns) > 1 else x_field
    x_data = [str(r.get(x_field, "")) for r in rows]
    y_data = [r.get(y_field, 0) for r in rows]
    series_data: list[Any] = (
        [{"name": x, "value": y} for x, y in zip(x_data, y_data, strict=False)]
        if chart_type == "pie"
        else y_data
    )
    return {
        "library": "echarts",
        "chart_type": chart_type,
        "title": title,
        "x_field": x_field,
        "y_field": y_field,
        "x_data": x_data,
        "series": [{"name": y_field, "type": chart_type, "data": series_data}],
    }
