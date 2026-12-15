# 第 2 轮审稿报告 — Doubao（初审）

- **裁决结果（Verdict）**: `CHANGES_REQUESTED`
- **阻断项数量**: 2

## 总结

Round 1 的 8 项 Doubao 阻断与 2 项 CodeBuddy 阻断，逐条核对后确认 8 项已实质性闭合：D-01 改为 AllowedStatement(StrEnum) 正向白名单并拒绝 exp.Command 与 CTAS，AM-02 补齐 RENAME/OPTIMIZE/ALTER ADD COLUMN 等否定用例；D-02 新增 §4.3 提交期异常捕获与幂等重放矩阵，AM-10 补提交期断言；D-03 用 draft_metric_spec 内存态替代跨层读文件；D-04 按 (current_stage or intent) 统一审批域，AM-09/AM-13 显式声明 approval_mode 与期望域；D-05 补入 graph.py:698 并给出方言优先级表；D-06 补 LLM 失败回落与 DDL FEEDBACK_RETRY；D-07 收口 OFFLINE_INTENT_KEYWORDS 并把 AM-05 升级为白名单门禁；D-08 拆为 AM-16a/AM-16b。CB-01 的黑名单权威源、CB-02 的 list_physical_mirrors 与 DUPLICATE_TABLE_EXISTS 也都落到章节（已核对 HubRepository 确有此方法，deliverable_status 为自由字符串，新增 commit_failed 无需改枚举）。但本轮新引入 1 项逻辑矛盾、并遗留 1 项同类安全缺口，两项都直接影响可验收性与既有非目标承诺，故仍为 CHANGES_REQUESTED：一是 CTAS 在 §3.1 被白名单硬拒，AM-03 却仍要求 CTAS 命中 SENSITIVE_COLUMN_VIOLATION，且 §3.1 还保留 CTAS 投影列扫描描述，检查顺序未定义导致断言不可满足、代码路径为死路；二是 AllowedStatement.SELECT 已定义却没有任何消费者，通道 1 只传 blacklists 未传 allowed_statements，只读链路仍会放行 ALTER ADD COLUMN 与被降级为 exp.Command 的 RENAME/OPTIMIZE，与 §1 非目标“不开放 ALTER/RENAME/OPTIMIZE”直接冲突（该结论已在上一轮实测复现）。这两项均为技术判断，不涉及业务口径，无需人工拍板。

## 阻断项（Blocking Issues）

- **[D2-01] (major, §1 非目标 / §3.1 / §3.3.4 通道 1)**: AllowedStatement.SELECT 是无消费者的死枚举，只读链路的安全缺口未闭合。§3.1 新增了 SELECT 与 CREATE_TABLE 两个枚举值，并在 validate_safe 上加了 allowed_statements 形参；但 §3.3.4 三通道矩阵里，通道 1（查询 SQL）调 evaluate_sql_ast 时只传 blacklists=rules，没有传 allowed_statements=frozenset({AllowedStatement.SELECT})，而 PolicyEnginePort.evaluate_sql_ast 也没有 allowed_statements 形参。结果是 SELECT 白名单永远不生效：实测 ALTER TABLE t ADD COLUMN x String 在 allow_ddl=False 下 is_valid=True 且零 violation，RENAME TABLE 与 OPTIMIZE TABLE 被 sqlglot 降级为 exp.Command 同样放行。这与 §1 非目标明写的“不开放 ALTER / RENAME / OPTIMIZE”矛盾，属于 D-01 同类问题只修了建表通道、没修查询通道。
  - **修改建议**: 二选一收敛：①把 allowed_statements 一并加到 PolicyEnginePort.evaluate_sql_ast 的签名，并在通道 1 传 frozenset({AllowedStatement.SELECT})（同时声明 WITH/UNION 属于合法 Select 顶层）；②若认为查询通道不必严格白名单，则从 §3.1 删除 AllowedStatement.SELECT，并把 §1 非目标的“不开放 ALTER/RENAME/OPTIMIZE”限定为“仅在 TABLE_CREATE 通道”，避免承诺与机制不一致。无论选哪条，都需在 AM-02 增加查询通道的 ALTER ADD COLUMN 与 exp.Command 否定用例。
- **[D2-02] (major, §3.1 安全校验升级 / AM-03)**: CTAS 的处置自相矛盾，AM-03 断言不可满足且留下死代码。§3.1 第 3.3 条要求 CREATE_TABLE 白名单拒绝 CTAS（not isinstance(stmt.expression, exp.Select)），但同段第 4 条又说要“补齐 exp.Create 下若存在 exp.Select 时的投影列/别名扫描，确保 *.phone 100% 触发 SENSITIVE_COLUMN_VIOLATION”，AM-03 也把 CTAS 投影 phone 断言为命中 SENSITIVE_COLUMN_VIOLATION。按前一条执行，CTAS 会在白名单阶段先返回 STATEMENT_NOT_ALLOWED，永远走不到黑名单扫描，投影列扫描分支成为不可达代码，AM-03 后半句必然为红；反之若先扫黑名单再判白名单，则“正向白名单独占拒绝”的语义被打乱，AM-02 的 CTAS 拒绝用例又会因违规码不同而抖动。检查顺序在 spec 中完全未定义。
  - **修改建议**: 单值化并写明检查顺序：建议先做白名单结构判定（CTAS 直接 STATEMENT_NOT_ALLOWED，fail-fast），随后在 §3.1 第 4 条删除 CTAS 投影列扫描描述（只保留 ColumnDef 扫描），AM-03 改为仅覆盖显式列定义 CREATE TABLE 的敏感列用例，并新增一条“CTAS → STATEMENT_NOT_ALLOWED”的正向断言；若业务上确实要保留 CTAS 敏感列检测，则必须显式声明“先黑名单扫描、命中即 SENSITIVE_COLUMN_VIOLATION，未命中再判白名单”，并把 AM-02 的 CTAS 用例同步改为该违规码。

## 非阻断建议（Non-Blocking Suggestions）

- AM-05 的白名单 AST 扫描范围只写了 packages/oda-agent 与 packages/oda-core，但 A/B 类清单里的 _SECRET_PATTERN 位于 oda-adapters/mock_adapters.py，_ASCII_WORD_RE / _CJK_RUN_RE 位于 oda-hub/retriever.py，这 3 处不在门禁覆盖内；建议把扫描根扩到 packages/*，否则退场后在这些包里重新引入业务正则不会被拦。
- AM-09 用 expression_sql 精确字符串相等断言，而通道 3 会把表达式交给 validate_safe，其 normalized_sql 会改变空白（实测 SUM(pay_amount)/COUNT(order_id) 规范化为 SUM(pay_amount) / COUNT(order_id)）；若实现落库规范化值，该断言会脆裂。建议断言“去除所有空白后相等”，或断言 AST 等价。
- §3.1 第 4 点“移除未使用的死常量 DESTRUCTIVE_EXPRESSIONS（或仅保留供只读模式内部引用）”仍是或式表述，建议单值化，避免实施时两种做法并存。
- §4.3 的幂等重放与 complexity_check 的重名拦截语义重叠：同一用户重复提交相同定义会走“幂等成功”而不是提示已存在，建议在 final_answer 里区分“新建成功”与“已存在（幂等重放）”两种文案，否则用户会误以为新建了一张表或一个指标。
