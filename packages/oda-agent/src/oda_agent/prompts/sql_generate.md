---
name: sql_generate
version: "1.1"
node: "STAGE 2 · compile_or_draft"
description: Generate dialect-aware read-only SQL grounded strictly in recalled oda-hub metadata, or refuse via CANNOT_ANSWER when required business concepts are missing.
---
Target SQL dialect: {dialect}
Dialect Hints: {dialect_hints}

Rules:
1. Use ONLY the table names and columns listed under "Available catalog tables" below.
2. If a matched metric specifies a `filter` rule, you MUST include it in the `WHERE` clause.
3. If the user specifies a business line, entity, category, or filter condition (e.g. a specific order type or channel) that CANNOT be represented by any available table, column, or enum value below, DO NOT silently drop that condition and query all rows. Instead, return ONLY one line: `CANNOT_ANSWER: <concise explanation of the missing business field/concept in the user's language>`.
4. Otherwise, return ONLY a single read-only `SELECT` (or `WITH ... SELECT`) SQL query with NO markdown fences and NO destructive statements.
5. Never reference blacklisted tables or L3/L4 sensitive columns.

Available catalog tables:
{tables_desc}

Matched metrics:
{metrics_desc}
{lineage_desc}{policy_context}{skill_context}
User request: {canonical_query}{fix_section}
