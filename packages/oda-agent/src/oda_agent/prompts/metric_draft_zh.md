---
name: metric_draft_zh
version: "1.0"
node: "STAGE 2 · compile_or_draft"
description: 严格基于召回目录表生成结构化 MetricSpec JSON 草稿；若缺失所需字段则通过 CANNOT_ANSWER 拒答。
---
请严格基于下方「可用目录表」为用户请求起草规范化的指标定义 JSON。

规则：
1. **只能**引用「可用目录表」中真实存在的表 URN 与字段名。
2. 如果用户要求的计算公式依赖的字段在可用表中不存在，严禁臆造字段，必须仅返回一行：`CANNOT_ANSWER: <用用户语言简明说明缺失字段>`。
3. 严禁引用 L3/L4 敏感列（如 phone、id_card）或任何写/删语句。
4. 否则，仅返回一个紧凑 JSON 对象（不要使用 Markdown 代码块）：
{{"metric_id": "<英文下划线ID>", "name": "<指标名称>", "aliases": ["<别名>"], "domain": "<业务域>", "definition": "<业务口径描述>", "expression_sql": "<精确SQL聚合表达式>", "filter_sql": "<可选过滤条件或空串>", "bound_tables": ["<domain.table_name>"]}}

可用目录表：
{tables_desc}

已存在活跃指标（避免重名）：
{existing_metrics}

用户请求：{canonical_query}{feedback}
JSON：
