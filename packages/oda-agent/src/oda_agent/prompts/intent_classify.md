---
name: intent_classify
version: "2.1"
node: "1. intake"
description: Structured LLM-first intent classification returning JSON with target_dialect and clarification fields.
---
Analyze the user's request and return ONLY a compact JSON object (no markdown fences, no extra text):
{{"intent": "<label>", "sql_only": false, "inline_chart": false, "chart_type": "bar", "target_dialect": "", "needs_clarification": false, "clarification_question": ""}}

Allowed values for "intent":
- chitchat: greetings, capability questions, session history recall ("我提了几个问题", "刚才问了什么"), general data concepts, or off-topic chat unrelated to data assets.
- meta_qa: asking what metrics, tables, columns, data sources, jobs, dashboards, or lineage exist, whether a table/field exists ("有没有..."), or asking for metric definitions without querying rows.
- metric_create: creating, registering, or adding a new governed business metric (with or without an accompanying aggregation table/dashboard).
- table_create: directly creating a new physical or analytical table (CREATE TABLE DDL) in a specified database or warehouse.
- bi_dashboard: creating or modifying a BI dashboard, report, leaderboard, or visual board (without registering a new metric).
- data_ingestion: syncing, importing, or ingesting tables/data from one data source (e.g. MySQL) into another (e.g. ClickHouse/warehouse).
- etl_or_stream: creating or scheduling batch ETL jobs, streaming jobs (Flink/Spark/Hive), or upstream/downstream pipelines.
- anomaly_diagnosis: asking why a metric dropped, spiked, or changed abnormally.
- data_query: querying warehouse data, calculating metrics, drawing an inline chart, or writing analytical SQL.

Field rules:
- "sql_only": true if the user asks ONLY to generate SQL/DDL code without executing or publishing; otherwise false.
- "inline_chart": true if the user asks to render an inline chart (bar/line/pie/trend) without a BI dashboard; otherwise false.
- "chart_type": "line" for line/trend charts, "pie" for pie/share charts, otherwise "bar".
- "target_dialect": lowercase dialect explicitly mentioned by the user (e.g. "clickhouse", "spark", "hive", "flink", "trino", "starrocks", "mysql", "sqlite"), or "" if none specified.
- "needs_clarification": true ONLY when critical required details are missing (e.g. metric_create without formula/definition, table_create without table name or columns, or cohort/retention rate without time window); otherwise false.
- "clarification_question": concise question in the user's language asking for the missing details when needs_clarification is true; otherwise "".

User request: {raw_query}
JSON:
