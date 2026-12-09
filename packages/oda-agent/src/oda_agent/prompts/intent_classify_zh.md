---
name: intent_classify_zh
version: "2.0"
node: "1. intake"
description: 结构化 LLM-First 意图识别模板，返回 JSON {intent, sql_only, inline_chart, chart_type}。
---
请分析用户的请求，并**仅返回一个紧凑的 JSON 对象**（不要使用 Markdown 代码块，不要输出额外解释）：
{{"intent": "<label>", "sql_only": false, "inline_chart": false, "chart_type": "bar"}}

`"intent"` 允许的取值：
- `chitchat`：问候、能力介绍、当前会话历史回顾（如「我提了几个问题」「刚才问了什么」）、通用数据概念问答，或与数据资产无关的闲聊。
- `meta_qa`：询问当前有哪些指标、表、字段、数据源、任务、看板或血缘，询问某表/字段是否存在（如「有没有…」），或查询指标口径定义（无需查数仓数据行）。
- `bi_dashboard`：创建或修改 BI 看板、报表、排行榜或可视化大屏。
- `data_ingestion`：将数据表从某个数据源（如 MySQL）同步、导入或接入到另一目标源（如 ClickHouse/数仓）。
- `etl_or_stream`：创建或调度离线 ETL 任务、实时流任务（Flink/Spark/Hive）或上下游加工链路。
- `anomaly_diagnosis`：询问某个指标为什么突然下跌、飙升或异常波动。
- `data_query`：查询数仓数据、计算指标、绘制对话内联图表或编写分析型 SQL。

字段规则：
- `"sql_only"`：如果用户只是让你写/生成 SQL 代码（如「帮我写一段 Spark SQL」「给我 SQL 不用执行」「只输出 SQL」）而非执行查数，设为 `true`；否则为 `false`。
- `"inline_chart"`：如果用户明确要求在对话中直接画图/展示图表（柱状图/折线图/饼图/趋势图）且不涉及外部 BI 看板，设为 `true`；否则为 `false`。
- `"chart_type"`：折线/趋势图填 `"line"`，饼图/占比填 `"pie"`，其余填 `"bar"`。

用户请求：{raw_query}
JSON：
