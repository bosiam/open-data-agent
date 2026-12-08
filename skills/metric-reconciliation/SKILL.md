---
name: metric-reconciliation
description: Reconcile BI/Tableau dashboard metrics against underlying warehouse tables to detect filter drift, grain mismatch, timezone/date boundary discrepancies, and upstream job delays.
triggers: 对账, 看板核对, 口径不一致, tableau, 数据对不上, 核对数值, reconcile, reconciliation
---

# Skill: BI & Warehouse Metric Reconciliation (`metric-reconciliation`)

## When to Use
Invoke this skill when a BI/Tableau dashboard value disagrees with an ad-hoc warehouse query, or during pre-release / post-release data acceptance testing.

## 4-Step Traceable Reconciliation Procedure

1. **Fetch Authoritative Definition (`oda-hub`)**
   - Call `recall_context` to retrieve the active `MetricSpec` (`expression_sql`, `filter_sql`, `bound_tables`) and static `existing_jobs` producing those tables.
2. **Check Upstream Data Freshness & Lineage**
   - Verify whether the latest partition (`dt`) is complete and whether the producing batch/ingestion job succeeded before comparing numbers.
3. **Run Side-by-Side Diff Query (Read-Only Sandbox)**
   - Execute the canonical metric SQL vs the BI dashboard's underlying SQL over the exact same absolute date window (`[start_dt, end_dt]`).
   - Compute `abs_diff = bi_val - dw_val` and `rel_diff_pct = abs_diff / NULLIF(dw_val, 0) * 100`.
4. **Root-Cause Attribution (Facts Only)**
   - Classify discrepancy into one of:
     - `FILTER_DRIFT` (e.g., BI missed `is_test = 0` or `status = 'paid'`)
     - `GRAIN_FANOUT` (duplicate rows from un-aggregated join)
     - `TIMEZONE_OR_WINDOW_DRIFT` (`created_at` vs `paid_at`, or inclusive vs exclusive end date)
     - `UPSTREAM_DELAY` (partition not backfilled yet)
   - Report **verifiable numbers and SQL evidence only**; do not fabricate business strategy recommendations.
