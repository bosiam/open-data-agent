# 06. MVP 简化边界与四阶段迭代计划

> 上一篇：[05. SPI 接口、数据模型与部署规范](05-spi-data-model-and-deploy.md) ｜ 验收基线：[specs/mvp-v0.1-golden-cases.md](specs/mvp-v0.1-golden-cases.md)

---

## 6.1 MVP 裁剪原则：Interface-First, Implementation-Thin

前五篇定义的是保证长期不返工的**终局可扩展骨架**；MVP 实施阶段**绝不一次性堆满全量表与外部适配器**，而是依托 **“双平面解耦 + 模块化单体 + 单组织双角色”** 模式，把第一版做薄、做稳、零外部重型依赖即可端到端跑通。

| 维度 | MVP 必须守住的“承重墙”（Day 1 钉死） | MVP 狠心简化/延后的能力（靠 SPI 后续零重构补齐） |
|---|---|---|
| **1. 交互与分包** | `oda-agent` 与 `oda-hub` 物理分包，控制面强制走 `HubClient`（MVP 注入 `InProcessHubClient`），执行面走 Skills → SPI Adapter | 暂不拆成多进程/K8s 微服务；MCP Server 暴露延后至 v0.2 |
| **2. 需求与路径** | **只做 2 类需求**：**即席查询（路径 A）+ BI 看板（路径 A / 单门禁发布）**（覆盖《22 业务场景库》前 11 例） | 数据 API、用户标签、特征工程、生产流/批作业、定时调度、异动并行诊断子图全部延后至 v0.2~v0.3 |
| **3. 数据池与持久化** | 慢变配置通过 `HubRepository` 先走 `YamlFileHubRepository`（`data_pool/*.yaml` + `drafts/` 独立追加，内置轻量内存向量 + BM25 RRF 混合检索）；**会话、Checkpoint、滑动摘要与个人记忆从 MVP 起直接落本地 SQLite (`oda_runtime.db`)** | 暂不写后台前端 CRUD 表单、暂不强绑独立外部向量库/ES/Redis；**等 Agent 流程稳定后**通过 `VectorIndexPort` / `HubRepository` 无缝切换为 Postgres + `pgvector` |
| **4. 编排与安全** | LangGraph 极简 6 节点 `StateGraph` + 意图按需召回 + `SqlglotValidator`（L1 多方言/只读/禁删/黑名单）+ 双角色 RBAC + 可配置 SoD；MVP Key 走 `.env` 读取 | 暂不做多轮复杂自愈（先支持 1 次自动改写 + 清晰报错）；不强依赖 Embedding 模型（Level 0 BM25 + 别名匹配）；L2 Calcite Sidecar 与外部审批流延后 |
| **5. 统一后台 UI** | **MVP v0.1 不重做后台界面**：数据池直接编辑 `data_pool/*.yaml` 或调极简 FastAPI 接口，仅提供最小对话测试入口 + Release 审批 API/极简页 | 完整 Web 管理后台（目录/指标可视化 CRUD + DB 加密 Key 管理 + 会话控制 + 黑名单配置）在流程验证通过后的 **M1.5 / M2** 无缝切入 |

---

## 6.2 四阶段迭代路线（M0 → v1.0 开源版）

![四阶段迭代路线图](assets/mvp-roadmap.svg)

| 里程碑 | 状态 | 范围与核心交付（全程保持厂商中立） | 验收标准（Done Criteria） |
|---|---|---|---|
| **M0 · 骨架与基准** | ✅ **已完成** | 1. 确立 **12 个 Golden Cases**（[mvp-v0.1-golden-cases.md](specs/mvp-v0.1-golden-cases.md)）；<br>2. 搭建 `oda-core`、`oda-hub`、`oda-agent`、`oda-adapters` 四包骨架与最小 SPI `Protocol`（含 `HubClient`、`HubRepository`、`IngestionPort`）；<br>3. 建立 `data_pool/` 电商种子 YAML 与 `tests/contract/`、`test_architecture_boundaries.py`。 | `ruff` / `mypy` / `pytest` 全部 0 报错；AST 硬拦截跨包违规与物理删除；零硬编码密钥。 |
| **M1 · MVP v0.1（文件池 + Agent 闭环）** | ✅ **已完成（`v0.1.0` 已开源）** | 1. 交付 **`YamlFileHubRepository`** 与 `InProcessHubClient`（零向量库/Embedding 依赖；会话/Checkpoint/滑动摘要落本地 SQLite）；<br>2. 交付 **LangGraph 6 阶段核心图**（含 `query_enhance` 绝对时间与多轮补全、意图驱动召回、L1 多方言 AST 护栏、SQL 报错自愈、`interrupt()/Command` 单门禁与可配置 SoD）；<br>3. 交付 **FastAPI 网关 + 交互式 CLI**（支持 Gemini/OpenAI/DashScope/DeepSeek/Ollama）与动态验证 GIF。 | L1/L2/L3 **30/30** 零 Token 回归全绿（含全部 12 Golden Cases 与 5 个安全/OLTP/禁删/SoD 负向用例）；L4 真实 Gemini 开放式评测 **8/8** 通过。 |
| **M2 · v0.2（安全接入 + 语义治理 + 后台）** | 🚧 **推进中** | **已完成**：Mock MySQL→ClickHouse 安全接入、`jobs.yaml`、`sql_only`（含 Spark/Flink/Hive）、分阶段域审批 Loop、免 BI 内嵌 ECharts、内存向量+BM25 RRF 混合检索、全路径轨迹监控与 `/trace` + **`OtlpTracingAdapter`（Arize Phoenix / OTLP 链路监测）**、`META_QA`/`CHITCHAT` 直出、**声明式规则引擎三段式策略关卡（`governance_rules.yaml` + `PolicyEnginePort`）**、**直接资源操作（`METRIC_CREATE` / `TABLE_CREATE`）与正向 AST 语句白名单及业务正则退场**、stdio MCP 与 15 项量化评测；<br>**待推进**：见下方 §6.3（OLAP 安全加列、领域知识库、一致性维度字典、AST 语义编译器、Web 会话页内联图表、记忆体系闭环）、Excel/CSV 上传自动落表与 `SqlAlchemyHubRepository`（Postgres）后台。 | L1–L3 全量 `pytest` + 15 项量化评测全绿（CI 实时校验）；全部 M2 完成后打通 `data_pool/*.yaml` 一键入库与 Web 门户闭环。 |
| **M3 · v0.3 / 开源 v1.0** | ⏳ 规划中 | 1. 扩展：**异构数据接入（`IngestionPort` + `ingestion_skill`，如 MySQL → ClickHouse/Hive，案例 22）**、标签/特征、`SchedulerPort` 调度适配器与异动并行诊断子图（案例 20）；<br>2. 开放 **`SkillRegistryPort`（热插拔行业 `SKILL.md` 技能包）**、上线 Level 1/2 向量案例记忆与 Bad Case 回流、可选 L2 SQL 静态校验 Sidecar、后台 Checkpoint Time-Travel Fork；<br>3. 完善 `docker-compose.quickstart.yml`、`22-Case Eval` CI 基准与 Adapter 开发指南，正式开源发布。 | 全量 22 场景 Eval 达标；新用户一条命令 5 分钟拉起独立演示环境。 |

---

## 6.3 下一版本 TODO 清单（v0.2 语义层与知识库升级）

- [x] **直接资源操作与业务正则退场（`METRIC_CREATE` / `TABLE_CREATE`）**（已完成，见 [v0.2-asset-mutation-and-regex-retirement.md](specs/v0.2-asset-mutation-and-regex-retirement.md)）
  - 已淘汰 5 处 C 类业务正则与伪造 SQL 短路，收口 `OFFLINE_INTENT_KEYWORDS` 与 `AllowedStatement` 正向白名单（`SELECT` / `CREATE_TABLE` / `EXPRESSION` + `ColumnDef` 敏感列扫描），打通纯新增指标与 OLAP 自定义建表审批闭环、insert-only 幂等重放与 OLTP 建表硬拦截（`AM-01`–`AM-16b` 全绿）。
- [ ] **OLAP 安全加列（`TABLE_ALTER` + `AllowedStatement.ALTER_TABLE_ADD`）**
  - 仅开放 `ADD COLUMN` / 列注释修改并增量更新 `CatalogPhysicalMirror.columns`，继续硬拦截 `DROP COLUMN` / `RENAME` / `MODIFY TYPE`。
- [ ] **领域知识库模块（`data_pool/knowledge/`）**
  - 维护版本化知识资产：`sql_examples.yaml`（Few-Shot 黄金 SQL 范例）、`business_docs.yaml`（业务口径/避坑/大促说明）、`dashboards.yaml`（BI/Tableau 看板与底表口径映射，打通已预留的 `existing_dashboards`）。
  - 复用 `oda-hub` 现有 `HybridRrfRetriever`（内存向量 + BM25 RRF，兼容 `VectorIndexPort`）在 `recall_context()` 中按需召回 Top-K 知识片段。
  - 消费闭环：`DATA_QUERY` / `ETL` 注入 `sql_generate.md`；`META_QA` 支持查询已有看板与业务规则；后续支持将审批驳回/人工纠错回流沉淀。
- [ ] **全局一致性维度字典（`data_pool/dimensions.yaml` + `MetricSpec` 扩展）**
  - 按基数分层：低基数维度（< 100 值，如 `region` / `channel` / `status`）维护静态 `values` + `value_aliases`（如「小程序」→ `'mini_program'`）与层级 `hierarchy`；高基数维度（`brand` / `sku_name` / `city`）仅声明 `cardinality: high` + `lookup_urn` 动态检索。
  - `catalog_overlays.yaml` 列级引用 `dimension_ref`（消除多表重复抄 `enum_dicts`）。
  - `MetricSpec` 新增 `allowed_dimensions`、`time_grains`、`aggregation_type`（`additive | semi_additive | non_additive`）与可选 `dim_joins`。
- [ ] **SQL 拼装层升级（`SemanticQueryPlan` → `sqlglot` AST 轻语义编译器）**
  - `packages/oda-agent/src/oda_agent/compiler.py` 从单表字符串拼接升级为「`SemanticQueryPlan` → `sqlglot` AST 编译」，支持多方言时间粒度函数（ClickHouse `toStartOfMonth` / Spark `date_trunc` / SQLite `strftime`）。
  - 维度值按 `value_aliases` 确定性归一后写入 `WHERE`；按 `dim_joins` 白名单自动补齐维表 `LEFT JOIN`。
  - 在 `compiler.py` + `guardrails` 拦截不可加指标（如日表 `dau`）跨天误 `SUM` 及未授权维度下钻，并将维度值映射与可加性约束同步注入 `sql_generate.md`。
- [x] **声明式规则引擎策略关卡（`data_pool/governance_rules.yaml` + `PolicyEnginePort` SPI）**（已完成，见 [v0.2-governance-policy-engine.md](specs/v0.2-governance-policy-engine.md)）
  - 分层作用域与合并策略：`global → domain → role → datasource → table`，配额与 OLTP 豁免采用 `specific_wins`（局部优先，支持大明细表限 90 天、轻量汇总表放宽至 730 天及只读从库极严配额放行），硬安全底线（黑名单表/L4 敏感列）采用 `tighten_only`（只紧不松），并已全部收编原 `blacklists.yaml`。
  - 三段式策略关卡（共用同一份 `governance_rules.yaml`）：① `query_enhance` 动态天花板全局语义短路（Gate 1）；② `complexity_check` 表级前置拦截与 `sql_generate*.md` 配额注入（Gate 2）；③ `guardrails`（及自愈复检）`sqlglot` AST 终检（Gate 3：`AUTO_REWRITE` / 1 次 `FEEDBACK_RETRY` / `WARN` / `BLOCK`）。
- [ ] **Web 会话页内联图表渲染（双轨展示）**
  - 默认轨：前端直接消费 `POST /api/chat` 已返回的 `chart_spec`（ECharts `option` JSON），在会话消息卡片内原生渲染交互式图表（支持 hover/缩放/导出 PNG）；CLI 侧同步支持导出单文件 `.html` 浏览器预览。
  - 高级分析轨：对接 `SandboxPort` 隔离沙箱跑 Python（`pandas`/`matplotlib`/`seaborn`），对热力图、箱线图、留存矩阵、回归预测等复杂统计图返回 PNG/SVG 附件并在会话页内直接展示。
- [ ] **记忆体系闭环与治理升级（对应 `docs/04` §4.5）**
  - 补齐 `sessions` 表、富结构 `task_messages`（`trace_id` / `draft_sql` / `chart_spec` / `execution_path`）与 `GET /api/sessions` 历史回放接口，以及 `user_preferences` 写入入口。
  - `memory_cases` 命名空间隔离（`personal:{user_id}` vs `org:{domain}`）与统一门禁：个人案例仅过自动脱敏护栏，**组织共享案例与记忆变更复用 `ReleaseBundle` + 域 Owner 审批 + SoD**（Owner 驳回签署的 Badcase 经脱敏后直接生效）。
  - `memory_cases` 双层过期失效（禁物理删除）：Sliding TTL（个人 90 天 / 组织 180 天，软标 `expired`）+ 元数据变更主动失效（表 `drift_warning`/下线、指标 `version` 升级、新增黑名单时标 `stale`），并打通 `active` 案例召回注入 `sql_generate.md` 闭环。
- [ ] **LLM 稳定性生产加固（对应 `docs/engineering/llm-reliability-and-guardrails.md`）**
  - 为 `BuiltinLangChainRouter` 增加可配置 `timeout`、`max_retries` 与按 Tier 配置的主备 Provider 自动故障转移/熔断机制。
  - 对支持原生 Structured Outputs 的模型启用 `with_structured_output()` / `response_format` 解码层约束（保留 Pydantic 校验兜底）。
  - 为 LLM 异常降级路径补充显式 `degraded=true` 标记与原因码并透出至 Trace/API 响应；接入定时 L4 在线模型回归监控上游模型漂移。
