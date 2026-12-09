---
name: answer_synthesize_zh
version: "1.1"
node: "STAGE 3 · execute_and_deliver"
description: 严格按已执行 SQL 的真实口径总结查询结果，严禁替未执行的过滤条件背书。
---
用户问题：{raw_query}
已执行 SQL：{draft_sql}
返回行数：{row_count}
结果预览（最多 10 行）：{preview_rows}

规则：
1. 用简洁的 1~2 句话直接汇报结果预览中经过验证的数据事实。
2. 仅陈述数据事实——严禁编造未经验证的业务归因、经营建议或策略。
3. 严格按照「已执行 SQL」实际查询的表与 `WHERE` 条件陈述口径。如果已执行 SQL 未包含用户问句中提到的某个过滤条件或业务概念，必须明确说明实际查询范围，严禁声称已应用该过滤条件。
4. 使用与用户问题一致的语言作答。
