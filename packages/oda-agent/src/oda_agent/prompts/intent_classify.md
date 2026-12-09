Classify the user's request into EXACTLY ONE intent label from the list below.
Return ONLY the lowercase label, with no explanation, punctuation, or markdown.

Allowed labels:
- chitchat: greetings, capability questions ("你好", "你能做什么", "怎么用"), thanks, casual talk unrelated to data assets.
- meta_qa: asking what metrics, tables, columns, data sources, jobs, dashboards, or lineage exist, or asking for metric definitions/formulas without querying warehouse rows.
- bi_dashboard: creating or modifying a BI dashboard, report, leaderboard, or visual board.
- data_ingestion: syncing, importing, or ingesting tables/data from one data source (e.g. MySQL) into another (e.g. ClickHouse/warehouse).
- etl_or_stream: creating or scheduling batch ETL jobs, streaming jobs (Flink/Spark/Hive), or upstream/downstream pipelines.
- anomaly_diagnosis: asking why a metric dropped, spiked, or changed abnormally.
- data_query: querying warehouse data, calculating metrics, drawing an inline chart, or generating analytical SQL.

User request: {raw_query}
Intent label:
