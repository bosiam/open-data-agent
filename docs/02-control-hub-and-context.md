# 02. 统一后台数据资产池与上下文工程

> 上一篇：[01. 架构总览与核心设计哲学](01-architecture-overview.md) ｜ 下一篇：[03. LangGraph 编排与 SQL 全链路](03-agent-orchestration-and-sql.md)

---

## 2.1 统一后台的“数据池”定位与三路汇聚

统一后台（`oda-hub`）是全平台的**控制与上下文面（Control & Context Hub）**，统一汇聚表目录、血缘、指标口径、案例记忆、会话、LLM 配置、安全黑名单与审批流；而实际的数据查询、批流任务提交与 BI 看板交付则由 Agent 通过 **执行面 Skills → SPI Adapters** 直接与外部系统交互，再将产物草稿与血缘回流上报至 `oda-hub`。

```mermaid
flowchart LR
    M1["1. 后台人工维护: CRUD 指标/表注释/domain标签/黑名单/LLM"] --> POOL["统一后台数据资产池 (目录/血缘/指标/案例/策略)"]
    M2["2. 外部 OpenAPI 上报与同步: 调度任务上报血缘 / 物理目录同步"] --> POOL
    M3["3. Agent+Skill 执行回流: 新指标草案 / SQL资产 / 血缘 / Bad Case"] --> POOL
    POOL -- "统一 Context Recall API (意图分流+黑名单过滤)" --> AGENT["oda-agent (LangGraph + Skills)"]
    AGENT -- "草稿写回 / Release提交" --> POOL
```

---

## 2.2 统一 Catalog 与三路写入防覆盖隔离（双表设计）

为避免“外部定时同步冲掉人工维护的业务注释/域标签”或“Agent 回流覆盖人工已确认口径”，后台采用 **物理镜像层 + 业务覆盖层 1:1 物理拆离（按标准三段式 `urn = catalog.schema.table` 关联）**：

| 数据层 | 写入主体 | 核心字段 | 隔离硬规则 |
|---|---|---|---|
| **物理镜像表**<br>`catalog_physical_mirrors` | 仅外部 Catalog 同步 / OpenAPI 物理上报 | `urn` (PK)、`engine_dialect`（`mysql \| clickhouse \| trino \| spark \| hive \| starrocks \| flink`）、`columns_json`（物理列名/类型/物理注释）、`partition_keys`、`row_count_est`、`source_system`、`last_synced_at` | 外部同步只 upsert 本表，**绝不触碰业务治理层** |
| **业务覆盖表**<br>`catalog_business_overlays` | 后台人工 + Agent 回流（仅限草稿） | `urn` (PK)、`domain`（可选分组标签，默认 `"default"`）、`business_alias`、`business_desc`、`sensitivity_overrides` (L1~L4)、`enum_dicts`、`owner`、`updated_by_source` (`manual \| agent_draft`)、`drift_warning`、`version` | 1. 物理列被删但业务层有引用时，置 `drift_warning=true` 告警，不自动删除；<br>2. Agent 回流只能写 `draft`，**绝不覆盖 `manual` 生效项**；<br>3. 读时合并，业务层优先于物理层 |

- **外部目录与凭证边界**：当后台挂载外部企业目录 Adapter（如 Gravitino / DataHub）时，平台通过 `CatalogPort` 同步物理镜像与 `engine_dialect`、通过 `CredentialPort` 按需下发临时连接凭证，**严禁在生成的 SQL `WITH (...)` 中硬编码数据库账号密码**。

### 2.2.1 统一数据源管理（`DATA_SOURCE`）与 Excel/CSV 上传落表

`oda-hub` 通过顶层 **`DATA_SOURCE`** 实体统一纳管所有业务库、数据仓库与上传文件源的连接及访问策略，并支持三种目录同步路径（直连 `information_schema`/Metastore 嗅探、外部企业目录同步、OpenAPI 上报或手工维护 YAML）：

| `source_role` 类型 | 典型实例 | 默认访问策略与风控 |
|---|---|---|
| **`oltp_business`**（业务库） | 业务 MySQL / PostgreSQL | **`allow_direct_query = false`（默认禁止 Agent 直查）**，防止重聚合打垮线上主库；默认仅用于 **Schema 嗅探** 与 **数据接入源（`allow_ingestion_source = true`，优先连只读从库）** |
| **`olap_warehouse`**（数据仓库） | ClickHouse / Hive / Trino / StarRocks / Spark | **`allow_direct_query = true`**，作为即席查询、BI 看板、批流加工与数据接入的主目标库 |
| **`uploaded_file`**（上传表格） | 业务用户上传的 Excel / CSV | 上传后自动解析 Sheet、推断类型并落表至本地分析引擎（DuckDB/SQLite）或数仓临时 Schema（生成 `urn = upload.<user_id>.<table>`），自动写入 `catalog_physical_mirrors` 并抽前 3 行样例；默认私有带 TTL 软归档，支持一键转为团队共享维表。**严禁将原始 Excel 全量行直接塞入 LLM Prompt** |

> **连接凭证安全**：`DATA_SOURCE` 的数据库账号密码复用 `LLM_PROVIDER` 的加密机制——通过 `ODA_MASTER_KEY` 加密落入 `encrypted_credentials` 或配置 `secret_ref`（`env://` / `vault://`），绝不明文落库，也绝不进入模型上下文。

---

## 2.3 元数据融入模型上下文的范围与渐进方式

### 1. 准入白名单 vs 严禁注入黑名单

| 类别 | 允许进入 LLM 上下文（白名单） | 绝不进入上下文（黑名单，受 §2.6 策略实时控制） |
|---|---|---|
| **业务语义** | 已生效的指标名录、术语映射、口径定义、标准 Join 图谱（按 `domain` 标签软优先） | 禁用/未生效指标或敏感内部口径 |
| **精简表结构** | 候选 Top-K 表的 `urn`、`engine_dialect`、业务注释、分层、分区键、核心列名与类型 | 命中黑名单的表（如 `ods_raw.*`）、未命中全库清单、宽表无关列 |
| **分布与样例** | 枚举字段 Top-10 字典、脱敏后的 3 行采样 | L3/L4 敏感明文（手机号/身份证/银行卡等） |
| **轻量血缘** | 上下游 1~2 跳实体摘要与表就绪度（仅按需在相关意图召回） | 全图海量血缘拓扑 JSON |
| **运行与凭证** | 目标方言、队列可用状态 | 数据库密码、LLM API Key、临时 Token、内网 IP |

### 2. 三段式渐进披露（Progressive Disclosure）与精准检索策略

```mermaid
flowchart LR
    REQ["canonical_query + 意图路由"] --> STEP1["阶段1 粗召回 (<=2K Tokens): 先查事实源active白名单, 按意图召回指标(阈值过滤) + Top-K 表摘要"]
    STEP1 --> STEP2["阶段2 精确捞列与裁剪 (<=4K Tokens): 候选<=3表直通, >3表做精排; 按命中表名精确取列(不做列向量检索), 宽表>40列裁剪 + 枚举字典 + 脱敏3行样例"]
    STEP2 --> STEP3["阶段3 代码级运行时注入 (0 LLM Token): 确定性注入 LIMIT / 黑名单拦截 / 临时凭证"]
```

- **表语义召回 + 列精确捞取**：表级文档走语义/关键词召回；列名本身语义极弱（如 `price2`、`status`），**严禁对列做向量相似度检索**，而是按命中表名从数据池精确捞取全部列，超宽表（>40 列）再按主键/分区键/指标依赖列裁剪。
- **结构化数据池是唯一事实源，向量索引只是副本**：绑定物理表的语义模型直接查结构化数据池（不走向量库）；业务术语/案例检索前，先从数据池查 `status = active` 的白名单 ID 再过滤索引——**启停指标或黑名单规则实时生效，无需重建向量**。

### 3. 检索能力 3 级平滑演进（LangGraph 节点零改动）

所有检索与索引同步均封装在 `oda-hub` 内部的 **`ContextRetriever` + `IndexSyncHook`** 之后；从 Level 0 升级到 Level 2 时，**`oda-agent` 的 LangGraph 图拓扑、节点与边完全无需修改**（候选表 `<= 3` 时自动跳过二次精排，直接进入精确捞列）：

| 演进等级 | 适用阶段与规模 | 检索实现 (`ContextRetriever`) | 索引同步 (`IndexSyncHook`) | 外部依赖 |
|---|---|---|---|---|
| **Level 0（默认）** | MVP v0.1（< 200 张表） | 结构化精确匹配 + BM25 关键词 + 业务别名/同义词 | `NoopIndexer`（零索引维护） | **无向量库、无 Embedding 模型** |
| **Level 1** | v0.2 成长版（200 ~ 5,000 表） | Postgres `pgvector` + BM25 → RRF 融合排序 | `PgVectorIndexer`（增改表/指标时异步更新） | 复用 Postgres，不引入新中间件 |
| **Level 2** | v0.3+ 企业版（5,000+ 表 / 多模态文档） | 独立向量库（Qdrant/Milvus）+ ES/OpenSearch + Rerank 模型 | 独立异步索引流水线 | 按需启用独立检索集群 |

---

## 2.3.1 存储演进：`HubRepository`（MVP 文件数据池 → 生产 DB 后台）

为了在 MVP 阶段先把精力聚焦在 Agent 核心流程验证、同时保证后续无缝切换为 Web 管理后台（DB），`oda-hub` 底层通过 **`HubRepository`** 抽象存储实现：

- **MVP 阶段（`YamlFileHubRepository`）**：按“表”拆分为独立 YAML 文件目录，支持多行 SQL（`|` 块语法）、人工直接编辑与 Git 版本追踪：
  ```text
  data_pool/
  ├── data_sources.yaml        # 业务库/数仓连接元信息与角色策略（密码走 .env / secret_ref，绝不写明文）
  ├── catalog_mirrors.yaml     # 物理表结构镜像与 engine_dialect（外部同步或手工维护）
  ├── catalog_overlays.yaml    # 人工维护的 domain / 业务注释 / 敏感分级
  ├── metrics.yaml             # 已生效指标口径、Join 关系与枚举字典
  ├── lineage.yaml             # 血缘关系（手工或外部脚本上报）
  ├── blacklists.yaml          # 上下文黑名单与双角色 RBAC 策略
  └── drafts/                  # Agent+Skill 生产回流的草稿与 ReleaseBundle（每单独立文件，天然防覆盖人工文件）
  ```
  > **安全红线**：LLM API Key **绝不放进 `data_pool/*.yaml`**（防止误提交 Git）；MVP 阶段统一从 `.env` 读取，待后台 DB 上线后再启用加密落库。
- **后台化阶段（`SqlAlchemyHubRepository`）**：等 Agent 流程与 10 个 Golden Cases 验证稳定后，将 `data_pool/*.yaml` 一键导入关系库（SQLite / Postgres），通过配置切换仓储实现并挂载 Web 管理界面，**`oda-agent` 与 `HubClient` 代码零改动**。

### 3. 语义层冷启动路径
1. **种子包导入**：通过 OpenAPI 导入行业核心指标 YAML（如电商 GMV、DAU、留存率、复购率）；
2. **存量 SQL 逆向抽取**：扫描已有 BI/调度 SQL，用 `SqlEnginePort` 提取表与聚合表达式生成指标草案供域 Owner 批量确认；
3. **即席探索软沉淀**：路径 A 探索结果被采纳后，一键发起指标沉淀进入数据池。

---

## 2.4 会话管理（Session & LangGraph Thread 控制面）

区分 **`Session`（交互窗口）↔ `Thread`（LangGraph `thread_id`）↔ `Task`（交付任务）** 三层模型（支持同平台多用户、多会话并行）：
1. **全景检索与卡死告警**：按 `user_id` / `domain` / `status` / `sop_path` / 耗时过滤，定位阻塞会话。
2. **生命周期与锁运维**：支持对异常会话执行**强制取消（Cancel）**、**软归档（Archive）**与**释放孤儿 `session_lock`**（全部写入 `AUDIT_LOG`，不支持物理删除）。
3. **全链路回放**：同屏查看 `TASK_MESSAGE`、`SKILL_CALL` 与 `otel_trace_id`（直达 Tracing 后端），敏感结果自动脱敏。
4. **Checkpoint 时间旅行（v0.3 增强）**：查看 `CheckpointStore` 历史快照 State Diff，支持从指定 `checkpoint_id` **Fork 重放**排障（不污染原生产交付）。

---

## 2.5 LLM 管理（模型注册、加密 Key 存储与分级路由）

1. **Provider & Model Registry**：统一纳管 **Gemini**（支持 OpenAI 兼容端点与可选原生 `langchain-google-genai`）、OpenAI 兼容协议、DashScope、DeepSeek、Anthropic 及企业内网 **vLLM / Ollama / SGLang** 私有模型；记录上下文窗口、能力标签（`tool_calling`、`structured_output`、`reasoning`）与 Token 单价，提供一键 `Test Connection` 探针。
2. **密钥安全存储（双模式，严禁明文落库）**：
   - **模式 A · 后台 Web 加密落库（默认易用）**：管理员在后台表单输入 API Key，后端使用 **`Fernet` / `AES-256-GCM` 加密**存入 `encrypted_api_key`，主加密密钥 `ODA_MASTER_KEY` 仅从环境变量注入（绝不落库），所有列表/详情接口脱敏返回 `sk-****1234`；
   - **模式 B · 外部引用（企业高敏推荐）**：支持填写 `secret_ref`（`env://DASHSCOPE_API_KEY`、`vault://...`）。
3. **节点级分级路由（`MODEL_ROUTE_POLICY`）**：按节点成本与复杂度分档——`tier_fast`（`intake` / `clarify` / `archive_memory`）、`tier_reasoning`（`semantic_match` / `draft_pipeline` / 诊断）、`tier_embedding` & `tier_rerank`。
4. **韧性与配额治理（v0.2+ 渐进启用）**：`primary → fallback_model_ids` 连续 429/5xx 自动熔断切流；按节点或全局配置 RPM/TPM 限流与月度预算；支持 Prompt 版本灰度。

---

## 2.6 权限与安全黑名单管理（与上下文护栏联动）

面向垂直数据团队，保持权限模型精简可控，将黑名单、自动护栏与双角色 RBAC 收口至后台热配置：
1. **极简双角色工具授权（Tool RBAC）**：区分 **`User`（普通使用方：业务/分析师/研发）** 与 **`Admin / Owner`（管理员与发布审批人）**，按角色控制允许装配的 Tool Group 与审批权限（详见 [04. 门禁与安全](04-governance-and-memory.md)）；SoD（审批人 != 申请人）支持开关配置（生产默认开启，单人/本地开发模式可关闭）。
2. **安全黑名单规则（`SECURITY_BLACKLIST`）**：
   - **上下文黑名单**：配置禁止进入模型上下文的库/表/字段模式（如 `ods_raw.*`、`*.phone`），`Context Recall` 实时剔除；
   - **敏感字段策略**：标注 L3/L4 列动作（`BLOCK_CONTEXT` / `MASK` / `DENY_EXPORT`）；
   - **高危 SQL 禁令**：配置禁用语句模式（如写操作、`CROSS JOIN` 无分区全表扫描），由 `SqlEnginePort` 执行前拦截。
3. **前期权限收紧原则（No Physical Delete）**：后台与 Agent 全链路均**不开放物理删除接口**，策略、模型、资产与会话一律使用 `disable / archive / offline` 软状态变更。

---

## 2.7 统一后台核心 API 契约（FastAPI）

| 域 | 方法与路径 | 用途 |
|---|---|---|
| **Agent 枢纽** | `POST /api/hub/context/recall` | 统一上下文召回（意图分流 + 黑名单裁剪 + 渐进返回） |
| | `POST /api/hub/assets/draft` | Agent+Skill 执行回流（写草稿指标/SQL 资产/血缘/Bad Case） |
| | `POST /api/hub/ingest/{catalog\|lineage\|metric}` | 外部系统/调度任务主动上报物理元数据、血缘或种子导入 |
| | `POST /api/hub/uploads/tabular` | 上传 Excel/CSV 自动落表并注册进 Catalog 物理镜像 |
| **数据源与目录** | `GET / POST / PATCH /api/admin/datasources` | 纳管业务库/数仓连接信息（加密凭据或 `secret_ref`）与访问策略 |
| | `POST /api/admin/datasources/{id}/sync` | 触发数据源连通性测试与表目录结构同步 |
| **发布审批流** | `GET /api/admin/releases` | 查询待办/历史 `Release Bundle` 审批单与草稿 Diff |
| | `POST /api/admin/releases/{id}/decision` | 提交审批通过/驳回（校验角色、幂等与 SoD 后唤醒 LangGraph） |
| | `POST /api/webhooks/approval` | 接收外部 OA/飞书/钉钉审批回调（验签 + `nonce` 防重放） |
| **会话管理** | `GET /api/admin/sessions` | 多维分页检索会话与活跃状态 |
| | `POST /api/admin/sessions/{id}/cancel` | 强制终止运行中任务并清理 `session_lock` |
| | `POST /api/admin/sessions/{id}/archive` | 软归档会话（禁止物理删除） |
| | `GET / POST /api/admin/threads/{id}/history\|fork` | Checkpoint 快照检视与分叉重放（v0.3） |
| **LLM 管理** | `GET / POST / PATCH /api/admin/llm/providers` | 注册/启停 Provider（加密存 Key 或 `secret_ref`，脱敏返回） |
| | `POST /api/admin/llm/providers/{id}/probe` | 连通性与 Tool-Calling / Structured-Output 健康探针 |
| | `GET / POST / PATCH /api/admin/llm/models` | 管理模型清单、能力标签与单价 |
| | `PUT /api/admin/llm/routes` | 配置节点分级路由、Fallback、限流与预算 |
| **权限与黑名单** | `GET / PUT /api/admin/rbac/roles` | 维护 `User / Admin` 角色工具白名单与 SoD 开关 |
| | `GET / POST / PATCH /api/admin/policies/blacklists` | 新增/启用/禁用黑名单与脱敏规则（仅支持软禁用，不物理删除） |
