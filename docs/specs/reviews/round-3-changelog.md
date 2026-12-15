# Round 3 修订说明（v1.2 → v1.3）

逐条闭合 Round 2 双方一致确认的 2 项阻断（`D2-01`、`D2-02`）及 4 项非阻断建议：

1. **D2-01 (major) — 已采纳（方案 ①）**：将 `allowed_statements: frozenset[AllowedStatement] | None = None` 同步加入 `PolicyEnginePort.evaluate_sql_ast()` 签名，并在 §3.3.4 通道 1 显式传入 `frozenset({AllowedStatement.SELECT})`（允许 `SELECT`/`WITH`/`UNION`，硬拒 `ALTER ADD COLUMN` 与 `RENAME`/`OPTIMIZE` 等 `exp.Command`），`AM-02` 补齐只读通道的 `ALTER ADD COLUMN` 与 `exp.Command` 否定用例。
2. **D2-02 (major) — 已采纳（白名单优先 Fail-Fast）**：在 §3.1 显式定义两阶段校验顺序「① 正向语句白名单结构判定 → ② 表/列黑名单扫描」；CTAS 在阶段 ① 即返回 `STATEMENT_NOT_ALLOWED`；删除不可达的 CTAS 投影扫描描述，仅保留 `exp.ColumnDef` 扫描；`AM-02` 断言 CTAS 返回 `STATEMENT_NOT_ALLOWED`，`AM-03` 聚焦显式列定义 `CREATE TABLE` 敏感列命中 `SENSITIVE_COLUMN_VIOLATION`。
3. **4 项非阻断建议 — 全部采纳**：
   - `AM-05` AST 扫描范围扩至全量 `packages/`（覆盖 `oda-core` / `oda-hub` / `oda-agent` / `oda-adapters`）；
   - `AM-09` 表达式断言改为去空白/AST 等价；
   - §3.1 单值化为直接删除未使用的 `DESTRUCTIVE_EXPRESSIONS` 常量；
   - §4.3 明确幂等重放时 `final_answer` 显式区分「已存在（幂等重放）」与「新建成功」。
