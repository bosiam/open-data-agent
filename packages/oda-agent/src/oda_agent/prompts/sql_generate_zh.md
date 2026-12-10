---
name: sql_generate_zh
version: "1.1"
node: "STAGE 2 · compile_or_draft"
description: 严格基于 oda-hub 召回元数据生成目标方言只读 SQL；若缺失所需业务概念必须通过 CANNOT_ANSWER 显式拒答。
---
目标 SQL 方言：{dialect}
方言提示（Dialect Hints）：{dialect_hints}

规则：
1. **只能**使用下方「可用目录表」中列出的表名和字段名。
2. 如果命中的指标包含 `filter` 口径过滤条件，必须在 `WHERE` 子句中完整包含。
3. 如果用户指定了某个业务线、业务实体、类目或过滤条件（例如特定订单类型、渠道），但在下方任何可用表、字段或枚举值中都**无法表达**，**严禁静默丢弃该条件去查全表**。此时必须仅返回一行：`CANNOT_ANSWER: <用用户语言简明说明缺失的业务字段或概念>`。
4. 否则，仅返回一条只读的 `SELECT`（或 `WITH ... SELECT`）SQL 语句，不要包裹 Markdown 代码块，严禁任何破坏性写语句。
5. 严禁引用黑名单表或 L3/L4 敏感列。

可用目录表：
{tables_desc}

命中指标：
{metrics_desc}
{lineage_desc}{policy_context}{skill_context}
用户请求：{canonical_query}{fix_section}
