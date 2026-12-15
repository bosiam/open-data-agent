# 第 2 轮审稿报告 — CodeBuddy（交叉复审）

- **裁决结果（Verdict）**: `CHANGES_REQUESTED`
- **阻断项数量**: 2

## 总结

Round 1 的 10 项阻断（D-01–D-08、CB-01–CB-02）逐条核对后确认已实质性闭合：AllowedStatement 正向白名单、提交期异常捕获与幂等重放、draft_metric_spec 内存态、审批域统一映射、graph.py:698 与方言优先级表、LLM 失败回落、OFFLINE_INTENT_KEYWORDS 收口、AM-16a/16b 拆分、黑名单权威源、list_physical_mirrors 与 DUPLICATE_TABLE_EXISTS 均已落到章节与验收。本轮新引入 2 项真实且相互独立的阻断：AllowedStatement.SELECT 无消费者导致只读链路安全缺口未闭合（D2-01），以及 CTAS 白名单硬拒与投影列黑名单扫描/AM-03 断言自相矛盾、检查顺序未定义（D2-02）。两项均为技术判断，可在 spec 层单值化收敛，不涉及业务口径分歧，无需人工拍板。全程严格只读，未修改任何文件。

## 阻断项（Blocking Issues）

- **[D2-01] (major, §1 非目标 / §3.1 / §3.3.4 通道 1)**: AllowedStatement.SELECT 是无消费者的死枚举。§3.1 定义了 SELECT 与 CREATE_TABLE 两个枚举值并给 SqlEnginePort.validate_safe 增加 allowed_statements 形参，但 §3.3.4 通道 1 调 policy_engine.evaluate_sql_ast(draft_sql, ..., blacklists=rules) 时只传 blacklists，且 PolicyEnginePort.evaluate_sql_ast 本身没有 allowed_statements 形参（已核对 ports.py:228-237），SELECT 白名单永不生效。现有 security.py 的 _check_statement_safety 对 ALTER ... ADD COLUMN（exp.Alter 文本不含 DROP）与降级为 exp.Command 的 RENAME/OPTIMIZE 均不报 violation，只读链路确实放行这两类语句，与 §1 非目标『不开放 ALTER / RENAME / OPTIMIZE』直接冲突——即 D-01 只修了建表通道、未修查询通道。
  - **修改建议**: 二选一并写进 spec：① 把 allowed_statements 加入 PolicyEnginePort.evaluate_sql_ast 签名并在通道 1 传 frozenset({AllowedStatement.SELECT})，声明 WITH/UNION 属合法 Select 顶层、内部不得含写节点；② 若查询通道不启用严格白名单，则从 §3.1 删除 AllowedStatement.SELECT，并把 §1 非目标的 ALTER/RENAME/OPTIMIZE 限定为『仅 TABLE_CREATE 通道』。两条均需在 AM-02 增加查询通道 ALTER ADD COLUMN 与 exp.Command 否定用例。
- **[D2-02] (major, §3.1 安全校验升级第 3.3/4 条 / AM-03)**: CTAS 处置自相矛盾且断言不可满足。§3.1 第 3.3 条要求 CREATE_TABLE 白名单拒绝 CTAS（not isinstance(stmt.expression, exp.Select)），第 4 条却要求扫描 exp.Create 下 exp.Select 投影列/别名以确保 phone 命中 SENSITIVE_COLUMN_VIOLATION，AM-03 也将 CTAS 投影 phone 断言为命中该违规码，而 AM-02 同时断言 CTAS 被白名单拒绝（STATEMENT_NOT_ALLOWED）。无论先白名单还是先黑名单，AM-02 与 AM-03 必有一红，且检查顺序全文未定义；若白名单先行，第 4 条的 CTAS 投影扫描分支还是不可达死代码。
  - **修改建议**: 单值化并显式写明顺序：建议白名单结构判定优先、CTAS 直接 STATEMENT_NOT_ALLOWED（fail-fast），删除 §3.1 第 4 条的 CTAS 投影扫描描述（仅保留 ColumnDef 扫描），AM-03 改为只覆盖显式列定义 CREATE TABLE 的敏感列用例，新增一条『CTAS → STATEMENT_NOT_ALLOWED』正向断言；若确需保留 CTAS 敏感列检测，则声明『先黑名单扫描、命中即 SENSITIVE_COLUMN_VIOLATION，未命中再判白名单』并把 AM-02 的 CTAS 违规码同步为该值，同时说明与 §3.3.2 DDL FEEDBACK_RETRY 的关系。

## 对 Doubao 意见的复核

- **D2-01** -> `AGREE`: 成立。§3.1 定义 AllowedStatement.SELECT 并给 SqlEnginePort.validate_safe 加 allowed_statements，但 §3.3.4 通道 1 走 PolicyEnginePort.evaluate_sql_ast 只传 blacklists，该 Port 签名确无 allowed_statements，SELECT 白名单是死枚举。security.py 的 _check_statement_safety 对 ALTER ADD COLUMN（exp.Alter 不含 DROP）与降级为 exp.Command 的 RENAME/OPTIMIZE 均不报 violation，只读链路确实放行，与 §1 非目标冲突。作者两条收敛路径均属 spec 层决策，无需业务方介入。
- **D2-02** -> `AGREE`: 成立。§3.1 第 3.3 条白名单拒绝 CTAS 与第 4 条 CTAS 投影列扫描、AM-03 的 CTAS 命中 SENSITIVE_COLUMN_VIOLATION 断言三者互斥，而 AM-02 又要求 CTAS 被白名单拒绝；由于检查顺序未定义，AM-02 与 AM-03 必有一红，且白名单先行时投影扫描分支不可达。单值化顺序并删去不可达分支（或统一黑名单优先并同步 AM-02 违规码）即可闭合，属可验收性硬要求，不构成业务分歧。

## 非阻断建议（Non-Blocking Suggestions）

- AM-05 的 AST 扫描根建议从 packages/oda-agent、packages/oda-core 扩到 packages/*：A/B 白名单中的 _SECRET_PATTERN 在 oda-adapters/mock_adapters.py、_ASCII_WORD_RE/_CJK_RUN_RE 在 oda-hub/retriever.py，现范围漏掉这 3 处，退场后在这些包重引业务正则不会被拦。
- AM-09 的 expression_sql 精确字符串相等断言建议改为去空白后相等或 AST 等价：通道 3 会把表达式交给 validate_safe，normalized_sql 会把 SUM(pay_amount)/COUNT(order_id) 规范化为带空格形式，若实现落库规范化值该断言会脆裂。
- §3.1 第 4 点『移除 DESTRUCTIVE_EXPRESSIONS（或仅保留供只读模式内部引用）』建议单值化为删除，避免实施时两种做法并存。
- §4.3 建议在 final_answer 中区分『新建成功』与『已存在（幂等重放）』两种文案，避免用户误以为新建了一张表或一个指标。
