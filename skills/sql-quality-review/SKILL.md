---
name: sql-quality-review
description: Data warehouse SQL quality review covering grain & deduplication, partition pruning, NULL join safety, dialect compatibility, and No-Delete/sensitive-column guardrails.
triggers: sql审查, sql检查, 粒度, 去重, 分区, sql review, quality review, 优化sql
---

# Skill: Data Warehouse SQL Quality Review (`sql-quality-review`)

## When to Use
Invoke this skill whenever reviewing, optimizing, or auditing analytical or ETL SQL queries before running them on a production warehouse or committing them to a scheduled DAG.

## 5-Point Deterministic Review Checklist

1. **Grain & Deduplication (粒度与去重)**
   - Verify `GROUP BY` keys match the requested business grain (`dt`, `region`, `category`, `user_id`).
   - Flag many-to-many `JOIN` fan-out risks where joining an order table with an order-item or user-tag table inflates `SUM(pay_amount)`. Require pre-aggregation CTEs or `COUNT(DISTINCT order_id)`.
2. **Partition Pruning (分区剪枝)**
   - For partitioned tables (`dt` / `ds`), require an explicit predicate on the partition column (avoid wrapping `dt` in functions like `DATE_FORMAT(dt, ...)` that disable pruning).
3. **Metric Filter Alignment (口径过滤对齐)**
   - Confirm standard exclusion filters from `oda-hub` (e.g., `is_test = 0 AND status = 'paid'`) are never dropped.
4. **NULL & Division Safety (空值与除零保护)**
   - Wrap denominators in `NULLIF(denom, 0)` and handle nullable dimensions with `COALESCE(..., 'unknown')`.
5. **Security & Dialect Guardrails (安全与方言护栏)**
   - Run `SqlglotValidator(dialect=target_dialect)` to enforce read-only / No-Delete (`DROP`/`DELETE`/`TRUNCATE` blocked), reject blacklisted tables (`ods_raw.*`) and L3/L4 columns (`*.phone`, `*.id_card`), and inject safe `LIMIT`.

## Output Format
Return a concise structured report with:
- **Status**: `PASS` | `WARN` | `BLOCK`
- **Findings**: numbered list with exact SQL clause & root cause
- **Suggested Rewrite**: dialect-validated SQL snippet
