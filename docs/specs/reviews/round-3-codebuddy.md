# 第 3 轮审稿报告 — CodeBuddy（交叉复审）

- **裁决结果（Verdict）**: `CHANGES_REQUESTED`
- **阻断项数量**: 2

## 总结

Round 2 的 2 项阻断确已闭合：D2-01 把 allowed_statements 同步加到 PolicyEnginePort.evaluate_sql_ast 并在通道 1 传 SELECT 白名单，D2-02 定义两阶段 Fail-Fast 顺序、CTAS 阶段 ① 拒绝并删除不可达投影扫描；4 项非阻断建议也全部落地。但本轮新增的『只读链路默认收敛为 SELECT 白名单』引入 1 项功能性回归，且白名单化替换 violation 词汇的爆炸半径未收口，两项均直接影响本次核心交付（指标创建）与零 Token 全绿前提，故仍为 CHANGES_REQUESTED。两项均为技术判断、修法明确，不涉及业务口径，无需人工拍板。全程严格只读，未修改任何文件。

## 阻断项（Blocking Issues）

- **[D3-01] (critical, §3.1 SPI 默认值 / §3.3.4 通道 3)**: 『not allow_ddl 且未显式传参即默认 frozenset({SELECT})』会把通道 3 的指标表达式全量误杀，切断本次要交付的核心功能。通道 3 调 validate_safe(expr, dialect, blacklists=rules, default_limit=None) 未传 allowed_statements，故走默认 SELECT 白名单；但指标表达式顶层不是 Select/Union——sqlglot.parse('SUM(pay_amount)/COUNT(order_id)', read='clickhouse')[0] 是 exp.Div，阶段 ① 直接返回 STATEMENT_NOT_ALLOWED。后果：AM-09 正向纯指标闭环永远建不出指标，AM-11 的断言码从 SENSITIVE_COLUMN_VIOLATION 漂成 STATEMENT_NOT_ALLOWED，且任何以表达式/片段形式调用 validate_safe 的未来场景同样被误杀。
  - **修改建议**: 二选一并写进 §3.1 与 §3.3.4：① 新增 AllowedStatement.EXPRESSION，语义为不做语句类型判定、仅校验可解析/禁删节点/敏感列黑名单，通道 3 显式传 frozenset({AllowedStatement.EXPRESSION})；② 让 allowed_statements 默认值保持 None（不隐式改变全局行为），仅在三通道矩阵各自显式传参，通道 3 传空集合表示跳过语句白名单。两条都需在 AM-09 补『表达式不被语句白名单误杀』断言，并在 AM-11 明确表达式路径的违规码。
- **[D3-02] (major, §3.1 阶段 ① / §5 迁移清单 / §6 AM-02)**: 白名单化统一替换 violation 词汇，但退场爆炸半径只收了 4 个 integration 文件，仍有 unit/contract/eval 与基线文档会红，与『零 Token 全绿』验收前提冲突。v1.3 规定所有语句安全判定收敛到正向白名单，DROP/DELETE/TRUNCATE/UPDATE/INSERT 等改返回 STATEMENT_NOT_ALLOWED；现存断言仍按旧码：tests/unit/test_security_and_guardrails.py:35、tests/contract/test_adapters_contract.py:37、tests/evals/run_live_eval.py:162 三处断言 NO_DELETE_VIOLATION，docs/engineering/eval-report.md 的 SC-01 基线亦记 NO_DELETE_VIOLATION。§5 未覆盖这些文件，交付后先出现红灯再回头补 spec。
  - **修改建议**: 二选一并写清：① 保留语义码兼容——白名单拒绝时按被拒语句类型映射回既有码（DROP/DELETE/TRUNCATE→NO_DELETE_VIOLATION，其余写语句→READONLY_VIOLATION），STATEMENT_NOT_ALLOWED 仅用于 ALTER/RENAME/OPTIMIZE/CTAS 等新增拒绝面；② 彻底切新码——§5 迁移清单补上上述三处测试与 eval-report.md 的 SC-01 基线，并在 §6 增一条 L1 用例固化『语句类型→违规码』映射表，防止后续再抖。

## 对 Doubao 意见的复核

- **D3-01** -> `AGREE`: 成立，且是本轮最关键的回归。§3.1 明确写了『not allow_ddl 且未显式传参时默认 SELECT 白名单』，而通道 3 确实未传 allowed_statements；指标表达式 SUM(pay_amount)/COUNT(order_id) 顶层为 exp.Div（已用 sqlglot 确认其非 Select/Union），会在阶段 ① 被 STATEMENT_NOT_ALLOWED 拒绝，直接使 AM-09 核心正向用例与 AM-11 负向用例都失效。新增 EXPRESSION 枚举或默认值保持 None 并在各通道显式传参，均为 spec 层决策，无需业务方介入。
- **D3-02** -> `AGREE`: 成立。白名单收敛把 DROP/DELETE 等违规码改为 STATEMENT_NOT_ALLOWED，而 §5 迁移清单仅列 4 个 integration 文件；Doubao 指出的三处 NO_DELETE_VIOLATION 断言与 eval-report.md SC-01 基线不在其中，会破坏『零 Token 全绿』。保持旧码兼容或补全迁移清单二选一即可，属技术收口，不构成业务分歧。

## 非阻断建议（Non-Blocking Suggestions）

- §3.1 阶段 ① 的 SELECT 白名单建议顺带写明对顶层 exp.Subquery、exp.Values、exp.Explain 的处置（当前只列 Select/Union/With），避免实施时对非典型顶层节点各自发挥。
- §4.2 TABLE_CREATE 的 Fail-Closed 建议补一句：已注册 OLAP 源为 0 时直接 BLOCKED(NO_OLAP_TARGET_AVAILABLE)，避免空集落到异常分支。
