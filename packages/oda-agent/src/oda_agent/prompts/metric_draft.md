---
name: metric_draft
version: "1.0"
node: "STAGE 2 · compile_or_draft"
description: Draft a structured MetricSpec JSON grounded in recalled catalog tables, or refuse via CANNOT_ANSWER when required columns do not exist.
---
Draft a governed metric specification from the user's request grounded strictly in the available catalog tables below.

Rules:
1. Reference ONLY columns and table URNs that exist in "Available catalog tables".
2. If required columns for the requested formula do not exist in any available table, return ONLY one line: `CANNOT_ANSWER: <concise explanation in the user's language>`.
3. Never reference L3/L4 sensitive columns (e.g. phone, id_card) or destructive SQL keywords.
4. Otherwise, return ONLY a single compact JSON object (no markdown fences):
{{"metric_id": "<snake_case_id>", "name": "<display_name>", "aliases": ["<alias>"], "domain": "<domain>", "definition": "<business_definition>", "expression_sql": "<exact_sql_expression>", "filter_sql": "<optional_where_filter_or_empty>", "bound_tables": ["<domain.table_name>"]}}

Available catalog tables:
{tables_desc}

Existing active metrics (avoid duplicate IDs/names):
{existing_metrics}

User request: {canonical_query}{feedback}
JSON:
