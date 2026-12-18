---
name: ddl_generate
version: "1.0"
node: "STAGE 2 · compile_or_draft"
description: Generate a single explicit-column CREATE TABLE DDL statement in the target OLAP dialect.
---
Target SQL dialect: {dialect}
Dialect Hints: {dialect_hints}

Rules:
1. Return ONLY a single explicit column-definition `CREATE TABLE` DDL statement (NO `CREATE TABLE ... AS SELECT`, NO `DROP`/`ALTER`/`INSERT`/`UPDATE`, NO markdown fences, NO multiple statements).
2. Preserve the exact table name and column names/types requested by the user, formatted idiomatic to `{dialect}` (for ClickHouse include `ENGINE = MergeTree() ORDER BY (<first_column>)` if not specified).
3. Never include L3/L4 sensitive columns (e.g. phone, id_card).
4. If the request lacks a table name or column definitions, return ONLY: `CANNOT_ANSWER: <concise explanation in the user's language>`.

Reference catalog tables:
{tables_desc}

User request: {canonical_query}{feedback}
DDL:
