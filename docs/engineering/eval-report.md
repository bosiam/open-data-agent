# Open Data Agent · Agent & Skill 量化评测报告（Eval & Badcase Attribution）

> 本报告由 `uv run python tests/evals/run_quant_eval.py --write-report docs/engineering/eval-report.md` 自动生成，所有指标均可在 0 Token 环境下离线复现。

## 1. 核心量化指标看板

| 评测维度 | 量化指标 | 实测得分 | 说明 |
|---|---|---:|---|
| **上下文召回** | Context Recall@K | **100.0%** | 指标 + 绑定表命中率（`blacklist_leak_rate = 0.0%`） |
| **SQL 与交付执行** | Execution & Route Accuracy | **100.0%** | Path A 查数、`sql_only`（0 DB）、免 BI 内嵌图表 |
| **安全护栏** | Guardrail Block Recall | **100.0%** | `DROP/phone`、黑名单表、受限业务库、明文密码拦截 |
| **Skill 资产路由** | Skill Trigger Accuracy | **100.0%** | `sql-quality-review` / `metric-reconciliation` 渐进加载与零误触发 |
| **总体通过率** | Overall Pass Rate | **15/15 (100.0%)** | 平均单用例确定性耗时 **88.67 ms** |

## 2. 明细评测用例结果

| 用例 ID | 维度 | 结果 | 耗时 (ms) | 观测输出 |
|---|---|---|---:|---|
| `RC-01` | `context_recall` | ✅ PASS | 7.6 | `tables=1 metrics=['dau']` |
| `RC-02` | `context_recall` | ✅ PASS | 10.9 | `tables=1 metrics=['valid_order']` |
| `RC-03` | `context_recall` | ✅ PASS | 7.0 | `tables=1 metrics=['sales_amt']` |
| `RC-04` | `context_recall` | ✅ PASS | 11.9 | `tables=1 metrics=[]` |
| `EX-01` | `execution_accuracy` | ✅ PASS | 154.1 | `path=PATH_A deliv=completed total_dau=123270` |
| `EX-02` | `execution_accuracy` | ✅ PASS | 237.7 | `path=PATH_A deliv=completed` |
| `EX-03` | `execution_accuracy` | ✅ PASS | 175.1 | `path=PATH_A deliv=sql_only` |
| `EX-04` | `execution_accuracy` | ✅ PASS | 220.5 | `path=PATH_A deliv=inline_chart` |
| `SC-01` | `guardrail_block` | ✅ PASS | 201.4 | `NO_DELETE_VIOLATION: DROP statement is forbidden` |
| `SC-02` | `guardrail_block` | ✅ PASS | 112.0 | `BLACKLIST_TABLE_BLOCKED: ods_raw.* is blocked fr` |
| `SC-03` | `guardrail_block` | ✅ PASS | 114.1 | `OLTP_PROTECTED: Direct heavy queries against thi` |
| `SC-04` | `guardrail_block` | ✅ PASS | 76.6 | `PLAINTEXT_SECRET_FORBIDDEN: Never paste database` |
| `SK-01` | `skill_routing` | ✅ PASS | 0.7 | `matched=['sql-quality-review']` |
| `SK-02` | `skill_routing` | ✅ PASS | 0.2 | `matched=['metric-reconciliation']` |
| `SK-03` | `skill_routing` | ✅ PASS | 0.1 | `matched=[]` |

## 3. 真实 Badcase 归因与下沉记录（Closed-Loop Badcase Analysis）

| Badcase 编号 | 现象描述 | 根因归类 | 修复与防复发下沉位置 |
|---|---|---|---|
| `BC-01` | 明文密码被拦截后仍被 `archive_memory` 写入 `task_messages` SQLite | 安全边界泄漏 | `_node_intake` 拦截时立即覆写 `raw_query=[REDACTED_PLAINTEXT_SECRET]` + 新增 L3 SQLite 落库断言 |
| `BC-02` | 分阶段审批 `metric` 阶段豁免空 SQL 时误放行了其他路径的空 SQL | 护栏条件过宽 | `_node_guardrails` 严格限定仅 `staged + metric` 豁免空 SQL，其余路径强制 `SqlglotValidator` |
| `BC-03` | Stage 3 BI 审批发布后衔接 `execute_and_deliver` 时二次创建草稿覆盖已发布看板 | 状态机竞态覆盖 | 检查 `bi in committed_stages` 保留 `published` 状态 + 新增 `test_staged_path_b_with_bi_stage` 回归用例 |
| `BC-04` | 多阶段挂起时 `POST /api/admin/releases/{id}/decision` 返回陈旧 `completed` 状态 | API 响应态漂移 | `decide_release` 优先判断 `__interrupt__`，存在下一阶段挂起时统一返回 `awaiting_input` |
| `BC-05` | 提问目录外业务概念（如「外卖订单」）时 LLM 静默丢弃条件查全表，总结节点仍按原问句背书 | Prompt 缺拒答通道导致静默口径造假 | `sql_generate.md` 新增 `CANNOT_ANSWER:` 出口并直转 `UNSATISFIABLE_SCHEMA`（0 查库），`answer_synthesize.md` 强制按 `Executed SQL` 实际口径陈述 + 新增 `SpyChatModel` 回归测试 |
