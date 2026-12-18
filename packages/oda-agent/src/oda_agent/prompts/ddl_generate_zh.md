---
name: ddl_generate_zh
version: "1.0"
node: "STAGE 2 · compile_or_draft"
description: 按目标 OLAP 方言生成单条显式列定义 CREATE TABLE DDL 语句。
---
目标 SQL 方言：{dialect}
方言提示：{dialect_hints}

规则：
1. **仅返回单条显式列定义的 `CREATE TABLE` 语句**（严禁生成 `CREATE TABLE ... AS SELECT` CTAS，严禁夹带 `DROP`/`ALTER`/`INSERT`/`UPDATE` 或多条语句，不要包裹 Markdown 代码块）。
2. 严格按用户指定的表名、字段名与类型生成符合 `{dialect}` 方言规范的建表语句（ClickHouse 若未指定引擎，默认使用 `ENGINE = MergeTree() ORDER BY (<首列>)`）。
3. 严禁包含 L3/L4 敏感列（如 phone、id_card）。
4. 若请求缺少表名或字段列表，仅返回一行：`CANNOT_ANSWER: <用用户语言说明缺失信息>`。

参考目录表：
{tables_desc}

用户请求：{canonical_query}{feedback}
DDL：
