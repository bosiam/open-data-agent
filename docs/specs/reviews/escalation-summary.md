# Spec 审稿转人工裁决摘要

- **状态**: `ESCALATED_TO_HUMAN`
- **Spec 路径**: `/home/iforgot985/bigdata-agent/agent-platform/open-data-agent/docs/specs/v0.2-asset-mutation-and-regex-retirement.md`
- **中止轮次**: 第 3 / 3 轮
- **生成时间**: 2026-12-15T17:52:39+08:00
- **Doubao 裁决**: `CHANGES_REQUESTED`（会话 ID: `38460431701770754`）
- **CodeBuddy 裁决**: `CHANGES_REQUESTED`（会话 ID: `01a278e8-15b0-7960-a199-ddf8d56ca54b`）

## 未解决的 Doubao 阻断项

- **[D3-01] (critical, §3.1 SPI 默认值 / §3.3.4 通道 3)**: 只读链路默认收敛为 frozenset({AllowedStatement.SELECT}) 会把通道 3 的指标表达式全量误杀，导致本次要交付的核心功能不可用。§3.1 把该默认值写在两个 SPI 的签名说明里（not allow_ddl 且未显式传参即生效），而 §3.3.4 通道 3 调 validate_safe(expr, dialect, blacklists=rules, default_limit=None) 时并未传 allowed_statements，于是走默认 SELECT 白名单；但指标表达式的顶层节点不是 Select 或 Union——实测 sqlglot.parse('SUM(pay_amount)/COUNT(order_id)', read='clickhouse')[0] 是 exp.Div，因此阶段 ① 会返回 STATEMENT_NOT_ALLOWED，AM-09（正向纯指标闭环）与 AM-11（负向表达式拦截）都无法按预期通过：前者永远建不出指标，后者的断言码也会从 SENSITIVE_COLUMN_VIOLATION 变成 STATEMENT_NOT_ALLOWED。同一问题还波及任何未来以表达式或片段形式调用 validate_safe 的场景。 — 建议: 二选一收敛并写进 §3.1 与 §3.3.4：① 新增 AllowedStatement.EXPRESSION，定义其语义为不做语句类型判定、仅校验可解析、禁删节点与黑/敏感列黑名单，通道 3 显式传 frozenset({AllowedStatement.EXPRESSION})；② 把 allowed_statements 默认值保持 None（不隐式改变全局行为），只在三通道矩阵里各自显式传参，通道 3 传空集合表示跳过语句白名单。无论选哪条，都需在 AM-09 增加表达式不被语句白名单误杀的断言，并在 AM-11 明确表达式路径返回的违规码。
- **[D3-02] (major, §3.1 阶段 ① / §5 迁移清单 / §6 AM-02)**: 白名单化统一替换了既有 violation 词汇，但退场爆炸半径只收了 4 个 integration 文件，仍有 3 处测试与 1 处 eval 基线会红，与零 Token 全绿的验收前提冲突。v1.3 规定所有语句安全判定统一收敛到正向白名单，DROP、DELETE、TRUNCATE、UPDATE、INSERT 等改返回 STATEMENT_NOT_ALLOWED；而现存断言仍按旧码写：tests/unit/test_security_and_guardrails.py:35 断言 violations 含 NO_DELETE_VIOLATION、tests/contract/test_adapters_contract.py:37 断言 blocked.error 含 NO_DELETE_VIOLATION、tests/evals/run_live_eval.py:162 断言 blocked_reason 含 NO_DELETE_VIOLATION，docs/engineering/eval-report.md:27 的 SC-01 基线也记的是 NO_DELETE_VIOLATION。§5 只列了 4 个 integration 文件，未覆盖上述 unit、contract、evals 与基线文档，交付后会先出现一片红灯，实施者才回头改 spec。 — 建议: 两条路择一并写清：① 保留语义码兼容，白名单拒绝时按被拒语句类型映射回既有码（DROP、DELETE、TRUNCATE 映射 NO_DELETE_VIOLATION，其余写语句映射 READONLY_VIOLATION），STATEMENT_NOT_ALLOWED 仅用于 ALTER、RENAME、OPTIMIZE、CTAS 等新增拒绝面；② 彻底切换新码，则 §5 迁移清单补上 test_security_and_guardrails.py:35、test_adapters_contract.py:37、run_live_eval.py:162 三处与 eval-report.md 的 SC-01 基线，并在 §6 增一条 L1 用例固化语句类型到违规码的映射表，防止后续再抖。

## 未解决的 CodeBuddy 阻断项

- **[D3-01] (critical, §3.1 SPI 默认值 / §3.3.4 通道 3)**: 『not allow_ddl 且未显式传参即默认 frozenset({SELECT})』会把通道 3 的指标表达式全量误杀，切断本次要交付的核心功能。通道 3 调 validate_safe(expr, dialect, blacklists=rules, default_limit=None) 未传 allowed_statements，故走默认 SELECT 白名单；但指标表达式顶层不是 Select/Union——sqlglot.parse('SUM(pay_amount)/COUNT(order_id)', read='clickhouse')[0] 是 exp.Div，阶段 ① 直接返回 STATEMENT_NOT_ALLOWED。后果：AM-09 正向纯指标闭环永远建不出指标，AM-11 的断言码从 SENSITIVE_COLUMN_VIOLATION 漂成 STATEMENT_NOT_ALLOWED，且任何以表达式/片段形式调用 validate_safe 的未来场景同样被误杀。 — 建议: 二选一并写进 §3.1 与 §3.3.4：① 新增 AllowedStatement.EXPRESSION，语义为不做语句类型判定、仅校验可解析/禁删节点/敏感列黑名单，通道 3 显式传 frozenset({AllowedStatement.EXPRESSION})；② 让 allowed_statements 默认值保持 None（不隐式改变全局行为），仅在三通道矩阵各自显式传参，通道 3 传空集合表示跳过语句白名单。两条都需在 AM-09 补『表达式不被语句白名单误杀』断言，并在 AM-11 明确表达式路径的违规码。
- **[D3-02] (major, §3.1 阶段 ① / §5 迁移清单 / §6 AM-02)**: 白名单化统一替换 violation 词汇，但退场爆炸半径只收了 4 个 integration 文件，仍有 unit/contract/eval 与基线文档会红，与『零 Token 全绿』验收前提冲突。v1.3 规定所有语句安全判定收敛到正向白名单，DROP/DELETE/TRUNCATE/UPDATE/INSERT 等改返回 STATEMENT_NOT_ALLOWED；现存断言仍按旧码：tests/unit/test_security_and_guardrails.py:35、tests/contract/test_adapters_contract.py:37、tests/evals/run_live_eval.py:162 三处断言 NO_DELETE_VIOLATION，docs/engineering/eval-report.md 的 SC-01 基线亦记 NO_DELETE_VIOLATION。§5 未覆盖这些文件，交付后先出现红灯再回头补 spec。 — 建议: 二选一并写清：① 保留语义码兼容——白名单拒绝时按被拒语句类型映射回既有码（DROP/DELETE/TRUNCATE→NO_DELETE_VIOLATION，其余写语句→READONLY_VIOLATION），STATEMENT_NOT_ALLOWED 仅用于 ALTER/RENAME/OPTIMIZE/CTAS 等新增拒绝面；② 彻底切新码——§5 迁移清单补上上述三处测试与 eval-report.md 的 SC-01 基线，并在 §6 增一条 L1 用例固化『语句类型→违规码』映射表，防止后续再抖。

## CodeBuddy 对 Doubao 意见的复核

- **D3-01** -> `AGREE`: 成立，且是本轮最关键的回归。§3.1 明确写了『not allow_ddl 且未显式传参时默认 SELECT 白名单』，而通道 3 确实未传 allowed_statements；指标表达式 SUM(pay_amount)/COUNT(order_id) 顶层为 exp.Div（已用 sqlglot 确认其非 Select/Union），会在阶段 ① 被 STATEMENT_NOT_ALLOWED 拒绝，直接使 AM-09 核心正向用例与 AM-11 负向用例都失效。新增 EXPRESSION 枚举或默认值保持 None 并在各通道显式传参，均为 spec 层决策，无需业务方介入。
- **D3-02** -> `AGREE`: 成立。白名单收敛把 DROP/DELETE 等违规码改为 STATEMENT_NOT_ALLOWED，而 §5 迁移清单仅列 4 个 integration 文件；Doubao 指出的三处 NO_DELETE_VIOLATION 断言与 eval-report.md SC-01 基线不在其中，会破坏『零 Token 全绿』。保持旧码兼容或补全迁移清单二选一即可，属技术收口，不构成业务分歧。

## 待人工决策

请基于以上未收敛分歧进行拍板，决定手动修订 Spec 或直接定稿。
