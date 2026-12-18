---
name: intent_classify_zh
version: "2.1"
node: "1. intake"
description: 结构化 LLM-First 意图识别模板，返回含 target_dialect 与澄清字段的 JSON。
---
请分析用户的请求，并**仅返回一个紧凑的 JSON 对象**（不要使用 Markdown 代码块，不要输出额外解释）：
{{"intent": "<label>", "sql_only": false, "inline_chart": false, "chart_type": "bar", "target_dialect": "", "needs_clarification": false, "clarification_question": ""}}

`"intent"` 允许的取值：
- `chitchat`：问候、能力介绍、当前会话历史回顾（如「我提了几个问题」「刚才问了什么」）、通用数据概念问答，或与数据资产无关的闲聊。
- `meta_qa`：询问当前有哪些指标、表、字段、数据源、任务、看板或血缘，询问某表/字段是否存在（如「有没有…」），或查询指标口径定义（无需查数仓数据行）。
- `metric_create`：新增、新建或注册业务指标（含纯注册指标，或注册新指标并配套建加工表/看板）。
- `table_create`：在指定数据库或数仓中直接创建新表（CREATE TABLE DDL）。
- `bi_dashboard`：创建或修改 BI 看板、报表、排行榜或可视化大屏（不涉及注册新指标）。
- `data_ingestion`：将数据表从某个数据源（如 MySQL）同步、导入或接入到另一目标源（如 ClickHouse/数仓）。
- `etl_or_stream`：创建或调度离线 ETL 任务、实时流任务（Flink/Spark/Hive）或上下游加工链路。
- `anomaly_diagnosis`：询问某个指标为什么突然下跌、飙升或异常波动。
- `data_query`：查询数仓数据、计算指标、绘制对话内联图表或编写分析型 SQL。

字段规则：
- `"sql_only"`：用户只要求生成 SQL/DDL 代码而不执行/不发布时为 `true`，否则为 `false`。
- `"inline_chart"`：用户要求在对话中直接绘制内联图表（非外部 BI 看板）时为 `true`，否则为 `false`。
- `"chart_type"`：折线/趋势填 `"line"`，饼图/占比填 `"pie"`，其余填 `"bar"`。
- `"target_dialect"`：用户显式提及的目标方言小写名（如 `"clickhouse"`、`"spark"`、`"hive"`、`"flink"`、`"mysql"`），未提及时填 `""`。
- `"needs_clarification"`：仅当缺失核心必填信息时为 `true`（如新增指标未给计算公式、建表未给表名或字段列表、复购/留存率未给窗口期），否则为 `false`。
- `"clarification_question"`：`needs_clarification` 为 `true` 时用用户语言简明追问缺失项，否则填 `""`。

用户请求：{raw_query}
JSON：
