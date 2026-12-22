# LLM 不稳定性工程治理与确定性防线

> **定位**：面向架构师、Agent 研发与评审者的工程专题文档，按「故障模式 → 确定性防线 → 源码锚点 → 测试覆盖 → 已知短板」梳理 `open-data-agent` 如何收敛大模型的随机性、幻觉与服务波动。
> **关联文档**：编排与状态机见 [03-agent-orchestration-and-sql.md](../03-agent-orchestration-and-sql.md)，门禁与审批见 [04-governance-and-memory.md](../04-governance-and-memory.md)，SPI 与模型路由见 [05-spi-data-model-and-deploy.md](../05-spi-data-model-and-deploy.md)，测试分层见 [mock-strategy-guide.md](mock-strategy-guide.md)。

---

## 一、核心工程原则

本项目不指望通过“反复调教 Prompt”让大模型本身变得绝对稳定，而是遵循三条底线原则：

1. **确定性外框包裹概率性内核**：安全红线、语句白名单、重试上限、状态流转与写操作审批全部由确定性代码与 LangGraph 状态机控制，LLM 仅负责受控的语义理解与草稿生成。
2. **显式退出优先于凑合输出**：每个关键 Prompt 必须提供显式拒答或原样返回通道（Escape Hatch），宁可阻断报错，绝不逼模型在缺少字段/枚举时静默丢弃过滤条件造假。
3. **失败有界、降级可控、自愈必复检**：所有 LLM 调用均设异常捕获与有界重试（最多 1 次自动重写/自愈），任何自愈后的 SQL 必须重新通过 AST 与策略门禁复检，杜绝旁路。

---

## 二、四类 LLM 不稳定故障模式与已落地防线

| 故障类别 | 典型失真表现 | 已落地确定性防线 | 源码锚点 | 测试锁定 |
|---|---|---|---|---|
| **1. 输出格式漂移** | 多吐 Markdown 围栏、缺字段、返回非枚举值、乱改 JSON 结构 | ① 默认 `temperature=0.0` 压低随机性；<br>② 统一 `strip_markdown_fences()` 剥离代码围栏；<br>③ Pydantic 强类型校验（`IntentClassification`、`MetricSpec`），校验失败即拒收走降级；<br>④ 全部 Prompt 收口至版本化 `prompts/*.md`（中英配对） | `oda_agent/model_router.py`<br>`oda_agent/state.py`<br>`oda_agent/nodes/llm_helpers.py`<br>`oda_agent/nodes/compile_draft.py` | `tests/unit/test_model_and_prompts.py`<br>`tests/unit/test_asset_mutation_unit.py` |
| **2. 语义幻觉与口径造假** | 捏造不存在的表/列、静默丢弃 WHERE 过滤条件、把不支持的枚举值强行改写、上游问句与下游总结口径不一致 | ① `sql_generate.md` 强制 `CANNOT_ANSWER: <原因>` 退出通道，代码层拦截为 `UNSATISFIABLE_SCHEMA`；<br>② 意图驱动召回仅注入脱敏后的真实目录 Schema 与枚举；<br>③ `answer_synthesize.md` 仅允许基于已执行 SQL 与真实结果行总结，禁止盲信原问句背书 | `oda_agent/prompts/sql_generate*.md`<br>`oda_agent/prompts/answer_synthesize*.md`<br>`oda_agent/nodes/compile_draft.py` | `tests/unit/test_model_and_prompts.py`（`SpyChatModel` 契约）<br>`tests/evals/run_live_eval.py` |
| **3. 危险 SQL 与越权写操作** | 生成 `DROP`/`DELETE`/`UPDATE`、扫描敏感列（`phone`/`id_card`）、`SELECT *`、笛卡尔积、直接往 OLTP 业务库建表或跳过审批 | ① **三段式声明式策略关卡**（Gate 1 全局时间跨度短路 → Gate 2 表/源级拦截与配额注入 → Gate 3 AST 终检）；<br>② `SqlglotValidator` 正向语句白名单（`AllowedStatement`: `SELECT`/`CREATE_TABLE`/`EXPRESSION`）+ `Column`/`ColumnDef` 敏感列扫描；<br>③ 写目标 Fail-Closed（多 OLAP 未指定走澄清、OLTP 建表硬阻断）；<br>④ 所有资产变更强制经 `release_gate`（LangGraph `interrupt()` + SoD 审批 + 最大 3 次驳回上限） | `oda_core/policy.py`<br>`oda_core/security.py`<br>`oda_agent/nodes/complexity.py`<br>`oda_agent/nodes/guardrails.py`<br>`oda_agent/nodes/delivery_release.py` | `tests/unit/test_asset_mutation_unit.py`<br>`tests/integration/test_governance_policy_gates.py`<br>`tests/integration/test_asset_mutation_flows.py` |
| **4. 调用可用性故障** | API 超时、网络抖动、限流（429）、上游抛异常、进程中途重启 | ① 三档分级路由（`tier_fast` / `tier_sql` / `tier_reasoning`）与多厂商切换（Gemini / OpenAI / DashScope / DeepSeek / Ollama）；<br>② 全部 LLM 调用包裹 `try/except`，异常时不炸图，降级至物理隔离的 `offline_fallback.py` / `compiler.py` / 静态模板；<br>③ LangGraph + SQLite Checkpoint 持久化，中断或重启后可断点恢复 | `oda_agent/model_router.py`<br>`oda_agent/offline_fallback.py`<br>`oda_agent/nodes/llm_helpers.py`<br>`oda_agent/runtime_store.py` | `tests/unit/test_model_and_prompts.py`（`_RaisingModel` 负向单测）<br>`tests/unit/test_architecture_boundaries.py`（P1 隔离门禁） |

---

## 三、关键有界自愈与防旁路链路

1. **策略违规自动重写（最多 1 次）**
   - 当 `guardrails`（Gate 3）命中可修复策略违规（`PolicyAction.FEEDBACK_RETRY`，例如 `SELECT *`、缺少分区列 `dt`）且 `guardrail_retry_count < 1` 时，携带具体违规原因回流 `compile_or_draft` 让 `tier_sql` 自动重写 1 次；
   - 若重写后仍违规，强制升级为硬阻断 `BLOCK` 并写审计日志，彻底杜绝无限循环烧 Token。
2. **执行报错自愈（最多 1 次 + 二次 AST 复检）**
   - `execute_and_deliver` 执行只读 SQL 失败时，将数据库真实错误信息回传 `tier_sql` 尝试修复 1 次；
   - 修复产出的 SQL **严禁直接执行**，必须再次通过 `policy_engine.evaluate_sql_ast()` 复检，防止模型借“报错修复”绕过黑名单或 LIMIT 约束。
3. **离线回退物理隔离（P1）**
   - 所有 0-Token 离线回退正则与关键词表严格收敛在 `offline_fallback.py`（由 `test_architecture_boundaries.py` 的 Python AST 门禁锁死，覆盖 `ast.Assign` 与 `ast.AnnAssign`），避免在线主流程退化为脆弱正则补丁。

---

## 四、当前已知短板与生产化加固清单

当前实现覆盖了 MVP 阶段的核心正确性与安全底线，但在高并发生产环境下仍有 4 项稳定性能力待补齐（已同步登记至 [docs/06-mvp-roadmap.md](../06-mvp-roadmap.md) §6.3）：

1. **显式超时、指数退避重试与跨 Provider 故障转移**
   - 现状：`BuiltinLangChainRouter.get_chat_model()` 构造 `ChatOpenAI` 时未显式配置 `timeout` / `max_retries`，且未实现主备 Provider 自动切换（如主模型 429 限流/5xx 时自动切备用厂商）与熔断器。
   - 目标：在 `model_router.py` 增加可配置 `timeout`、`max_retries` 与按 Tier 配置的主备 Fallback 链。
2. **API 级原生 Structured Outputs 约束**
   - 现状：意图分类与指标草稿依赖 Prompt 约定 JSON + Python 事后校验。
   - 目标：对支持原生结构化输出的 Provider 启用 `with_structured_output()` / `response_format`，从解码层降低格式失败率，并保留现有 Pydantic 校验作为兼容兜底。
3. **显式降级可观测标记（`degraded=true`）**
   - 现状：`_generate_sql_with_llm` 异常会写 `llm_sql_gen_error` trace，但 `_classify_intent_with_llm`、`_rewrite_followup_with_llm` 等异常目前静默返回 `None` 走离线回退，前端与用户无法直接感知“本轮已降级”。
   - 目标：在 `AgentState` 与 Trace Span 中补充统一 `degraded` 标记与原因码（如 `LLM_TIMEOUT_FALLBACK`），并在 CLI/API 响应中透出。
4. **定时在线模型回归监控**
   - 现状：L4 真实模型评测（`tests/evals/run_live_eval.py`）目前为本地发布前手动执行。
   - 目标：接入独立定时工作流（不阻塞日常离线 CI），周期性检测上游云端模型静默升级带来的路由、拒答与 SQL 质量漂移。
