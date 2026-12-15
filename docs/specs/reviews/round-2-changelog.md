# Round 2 修订说明（v1.1 → v1.2）

逐条回应 Round 1 Doubao (`D-01`–`D-08`) 与 CodeBuddy (`CB-01`–`CB-02`) 全部 10 项阻断与非阻断建议：

1. **D-01 (critical) — 已采纳**：删除“复用 `DESTRUCTIVE_EXPRESSIONS`”的黑名单思路，新增强类型 `AllowedStatement(StrEnum)`（`SELECT` / `CREATE_TABLE`）实现**严格正向语句白名单**：强制单条语句、拒绝 `exp.Command`（`RENAME`/`OPTIMIZE`）、拒绝 `ALTER` / `CREATE VIEW` / `UPDATE` / `INSERT` / `MERGE` / CTAS；`AM-02` 补齐上述全部否定用例。
2. **D-02 (critical) — 已采纳**：新增 §4.3「提交期失败与重放语义」——`atomic_commit` 显式捕获 `ValueError` / `OSError` 写 `ATOMIC_COMMIT_FAILED` 审计并返回 `status="failed"`（绝不裸抛）；明确 `ReleaseBundle` 由 `decide_release()` 翻状态；定义内容指纹幂等重放规则，并在 `AM-10` 增加提交期异常捕获断言。
3. **D-03 (major) — 已采纳**：在 `AgentState` 新增 `draft_metric_spec: dict[str, Any]`，由 `compile_or_draft` 写入草稿文件时同步回填内存态，`guardrails` 通道 3 直接消费，杜绝 `oda-agent` 跨层直读 `oda-hub` 文件。
4. **D-04 (major) — 已采纳**：新增 §4.1 统一按 `(current_stage or intent)` 映射 `approver_domain`（`metric_create` → `metric_owner`、`table_create` → `data_eng_owner`），消除 `bundled`/`staged` 差异；`AM-09`、`AM-13` 显式声明 `approval_mode`、`stage` 与期望审批域。
5. **D-05 (major) — 已采纳**：核实 `graph.py:698` 确为 `_EXPLICIT_DIALECT_RE` 第 3 处使用点，已补入 §2C 并明确离线替代；新增 §3.3.3「方言解析优先级表」，明确 LLM `target_dialect` 不得覆盖已唯一命中的表级方言。
6. **D-06 (major) — 已采纳（精简同构版）**：在 §3.3.2 补齐 `metric_draft` / `ddl_generate` 失败回落离线模板策略，并将通道 2（DDL）可修复语法/结构违规接入 `FEEDBACK_RETRY`（上限 1 次，复用 `guardrail_retry_count`）。
7. **D-07 (major) — 已采纳**：扩写 §2B 例外条款，将 3 组离线词表统一收口至数据驱动常量 `OFFLINE_INTENT_KEYWORDS`（零新增业务 `re.compile`）；`AM-05` 升级为白名单式 AST 扫描。
8. **D-08 (major) — 已采纳**：`AM-16` 单值化拆分为 `AM-16a`（未指定目标库且多 OLAP 源 → 必须 `clarify`）与 `AM-16b`（同时提及多 OLAP 源 → 必须 `BLOCKED(AMBIGUOUS_TARGET_SOURCE)`）。
9. **CB-01 (critical) — 已采纳并明确权威源**：在 §3.3.4 明确通道 1/2/3 统一消费 `self._collect_blacklist_rules(state)`（底层由 `hub_client.list_blacklists()` 从 `governance_rules.yaml` 经 `derive_blacklist_rules()` 派生 + 表级 `sensitivity_overrides`），并在 `AM-03` / `AM-11` 明确黑名单仅由 `governance_rules.yaml` 声明。
10. **CB-02 (major) — 已采纳**：`HubClient` 新增 `list_physical_mirrors()`；`TABLE_CREATE` 注册前校验规范化 URN——已存在且列定义不同拒绝覆盖 `DUPLICATE_TABLE_EXISTS`（同列定义幂等成功），并修正 §4.3 副作用表述与 `AM-13` 负向断言。
11. **非阻断建议**：同步采纳 `AM-04` 标为节点级单测、`AllowedStatement(StrEnum)`、`promote_metric_draft` 大小写不敏感精确集合匹配、可配置 `ODA_DEFAULT_SCHEMA`（默认 `ads`）及 §6 测试目录映射。
