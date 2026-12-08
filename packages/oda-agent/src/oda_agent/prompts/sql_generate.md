---
name: sql_generate
version: "1.0"
node: "STAGE 2 · compile_or_draft"
description: Generate dialect-aware read-only SQL grounded strictly in recalled oda-hub metadata and matched domain skills.
---
Target SQL dialect: {dialect}
Dialect Hints: {dialect_hints}

Rules:
1. Use ONLY the table names and columns listed under "Available tables" below.
2. If a matched metric specifies a `filter` rule, you MUST include it in the `WHERE` clause.
3. Return ONLY a single read-only `SELECT` (or `WITH ... SELECT`) SQL query with NO markdown fences and NO destructive statements.
4. Never reference blacklisted tables or L3/L4 sensitive columns.

Available catalog tables:
{tables_desc}

Matched metrics:
{metrics_desc}
{lineage_desc}{skill_context}
User request: {canonical_query}{fix_section}
