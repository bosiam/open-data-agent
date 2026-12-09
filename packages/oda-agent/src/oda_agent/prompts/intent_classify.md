---
name: intent_classify
version: "2.0"
node: "1. intake"
description: Structured LLM-first intent classification returning JSON {intent, sql_only, inline_chart, chart_type}.
---
Analyze the user's request and return ONLY a compact JSON object (no markdown fences, no extra text):
{{"intent": "<label>", "sql_only": false, "inline_chart": false, "chart_type": "bar"}}

Allowed values for "intent":
- chitchat: greetings, capability questions, session history recall ("我提了几个问题", "刚才问了什么"), general data concepts, or off-topic chat unrelated to data assets.
- meta_qa: asking what metrics, tables, columns, data sources, jobs, dashboards, or lineage exist, whether a table/field exists ("有没有..."), or asking for metric definitions without querying rows.
- bi_dashboard: creating or modifying a BI dashboard, report, leaderboard, or visual board.
- data_ingestion: syncing, importing, or ingesting tables/data from one data source (e.g. MySQL) into another (e.g. ClickHouse/warehouse).
- etl_or_stream: creating or scheduling batch ETL jobs, streaming jobs (Flink/Spark/Hive), or upstream/downstream pipelines.
- anomaly_diagnosis: asking why a metric dropped, spiked, or changed abnormally.
- data_query: querying warehouse data, calculating metrics, drawing an inline chart, or writing analytical SQL.

Field rules:
- "sql_only": true if the user is asking you to write/generate SQL code (e.g. "帮我写一段 Spark SQL", "给我 SQL 不用执行", "SQL only") rather than execute and return query rows; otherwise false.
- "inline_chart": true if the user explicitly asks to draw/render a chart/plot (bar/line/pie/trend) inline without a BI dashboard; otherwise false.
- "chart_type": "line" for line/trend charts, "pie" for pie/share charts, otherwise "bar".

User request: {raw_query}
JSON:
