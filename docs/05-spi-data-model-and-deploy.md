# 05. SPI 接口矩阵、数据模型与部署规范

> 上一篇：[04. 审批门禁、安全与记忆体系](04-governance-and-memory.md) ｜ 下一篇：[06. MVP 简化边界与迭代计划](06-mvp-roadmap.md)

---

## 5.1 全模块 SPI 抽象矩阵（接口与实现彻底解耦）

控制面能力收口于 `oda-hub`，执行面能力由 Agent Skills 通过 SPI 接口层调用外部数据系统；`oda-core` 与 `oda-agent` 严禁直接 `import` 右侧任何具体外部实现：

| 模块域 | SPI 接口（`Port`） | 核心抽象方法与契约 | 官方默认 / 参考实现 | 可自由替换的其他实现 |
|---|---|---|---|---|
| **Agent↔后台** | `HubClient` | `recall_context()`、`upsert_draft()`、`submit_release()`、`report_lineage()` | `InProcessHubClient`（MVP 单进程） | `HttpHubClient`（拆分部署）/ MCP Server |
| **后台数据池仓储** | `HubRepository` | `load_catalog()`、`load_metrics()`、`load_policies()`、`save_draft()`、`commit_release()` | `YamlFileHubRepository`（MVP 文件池） | `SqlAlchemyHubRepository`（SQLite / Postgres DB） |
| **目录与凭证** | `CatalogPort` + `CredentialPort` | `sync_physical_tables()`、`get_sample(urn)`、`vend_credentials(urn)` | `BuiltinCatalogPool` / `GravitinoAdapter` | DataHub / Unity Catalog / Hive Metastore / Mock |
| **血缘关系** | `LineagePort` | `get_lineage(urn, depth)`、`check_upstream_readiness()`、`emit_lineage(event)` | `SqlglotStaticLineage` / `OpenLineageMarquezAdapter` | DataHub Lineage / Apache Atlas / `NoopLineage` |
| **语义翻译** | `SemanticPort` | `resolve_metric(name, domain)`、`compile_query(ast, dialect)` | `BuiltinSemanticAdapter` | Cube Core / dbt MetricFlow |
| **SQL 校验转译** | `SqlEnginePort` | `validate_safe(sql, dialect)`、`extract_refs(sql)`、`inject_guardrails()`、`transpile(sql, read, write)` | `SqlglotValidator`（L1）+ `CalciteSidecar`（L2 可选） | 引擎原生 Dry-Run / 自定义方言校验器 |
| **数仓查询引擎** | `QueryPort` | `explain_sql(sql, dialect)`、`execute_readonly(sql, limit)` | `SqliteQueryAdapter` / `DuckDBAdapter` / `TrinoAdapter` | MySQL / ClickHouse / StarRocks / Doris |
| **异构数据接入** | `IngestionPort` | `generate_sync_spec(src, dst)`、`submit_draft_sync()`、`publish_sync()`、`get_sync_status()` | `MockIngestionAdapter` / `SeaTunnelAdapter` | DataX / Flink CDC / Airbyte / Spark JDBC |
| **离线批处理** | `BatchComputePort` | `explain_sql()`、`submit_draft_job()`、`publish_job()`、`get_job_status()` | `MockBatchAdapter` / `SparkAdapter` | Hive / MaxCompute / Snowflake |
| **实时流计算** | `StreamComputePort` | `validate_flink_sql()`、`submit_draft_stream()`、`publish_stream()`、`get_lag_status()` | `MockStreamAdapter` / `DinkyFlinkAdapter` | Flink SQL Gateway / Kafka Streams |
| **任务调度** | `SchedulerPort` | `create_workflow_draft()`、`check_conflict()`、`online_workflow()` | `DolphinSchedulerAdapter` | Airflow / Dagster / Temporal |
| **BI 可视化** | `BIPort` | `sync_dataset()`、`create_draft_dashboard()`、`publish_dashboard()` | `MockBIAdapter` / `SupersetBIAdapter` | Metabase / Lightdash / Grafana / 自研 BI |
| **执行沙箱** | `SandboxPort` | `run_readonly_sql()`、`run_python()` | `ReadonlyQuerySandbox` + `DockerPythonSandbox` | K8s Ephemeral Pod / gVisor / DuckDB |
| **模型路由** | `ModelRouterPort` | `get_chat_model(node)`、`embed()`、`rerank()`、`probe()` | `BuiltinLangChainRouter` / `LiteLLMAdapter` | vLLM Direct / 企业 AI Gateway |
| **领域技能包** | `SkillRegistryPort` | `list_skill_summaries()`、`load_skill(skill_id)` | `LocalFilesystemSkillAdapter` | Git / S3 远程 Skill 仓库 |
| **审批与通知** | `ApprovalPort` + `NotificationPort` | `create_approval(bundle)`、`send_card(target, payload)` | `BuiltinWorkbenchApproval` + `WebhookNotifier` | 外部审批 API / Jira / 飞书 / 企微 / Slack |
| **存储与锁** | `CheckpointStore` / `MemoryStore` / `LockPort` | LangGraph `BaseCheckpointSaver`、`BaseStore`、`acquire(key, ttl)` | MVP SQLite+InMemory / 生产 Postgres+Redis | Qdrant / OpenSearch / Etcd |
| **可观测追踪** | `TracingPort`（OTel 标准） | 标准 OTel Span 导出与 Trace URL 解析 | `OTelLangfuseAdapter` | Arize Phoenix / Jaeger / Grafana Tempo |

---

## 5.2 核心数据模型（ER 图 · 厂商中立 + 双表目录隔离 + 无多租户冗余）

```mermaid
erDiagram
    DATA_SOURCE ||--o{ CATALOG_PHYSICAL_MIRROR : contains
    CATALOG_PHYSICAL_MIRROR ||--o| CATALOG_BUSINESS_OVERLAY : overlaid_by
    USER ||--o{ SESSION : opens
    SESSION ||--o{ TASK : contains
    SESSION ||--o{ SESSION_TURN_SUMMARY : summarizes
    TASK ||--o{ TASK_MESSAGE : contains
    TASK ||--|| REQUIREMENT_SPEC : clarifies
    TASK ||--o{ DATA_LOGIC_ASSET : produces
    DATA_LOGIC_ASSET ||--o{ DELIVERABLE : published_as
    TASK ||--o{ RELEASE_BUNDLE : triggers
    TASK ||--o{ SKILL_CALL : invokes
    TASK ||--|| MEMORY_CASE : archived_as
    TASK ||--o{ AUDIT_LOG : records
    USER ||--|| USER_PREFERENCE : has
    ROLE_POLICY ||--o{ USER_PREFERENCE : binds
    SECURITY_BLACKLIST ||--o{ ROLE_POLICY : enforces
    LLM_PROVIDER ||--o{ LLM_MODEL : provides
    LLM_MODEL ||--o{ MODEL_ROUTE_POLICY : routed_by

    DATA_SOURCE {
        string source_id PK
        string name
        enum source_role
        string engine_dialect
        json connection_config
        string encrypted_credentials
        string secret_ref
        boolean allow_direct_query
        boolean allow_ingestion_source
        enum status
        datetime updated_at
    }
    CATALOG_PHYSICAL_MIRROR {
        string urn PK
        string source_id FK
        string engine_dialect
        string source_system
        json columns_json
        json partition_keys
        bigint row_count_est
        datetime last_synced_at
    }
    CATALOG_BUSINESS_OVERLAY {
        string urn PK
        string domain
        string business_alias
        text business_desc
        json sensitivity_overrides
        json enum_dicts
        string owner
        enum updated_by_source
        boolean drift_warning
        enum status
        int version
    }
    SESSION {
        string session_id PK
        string domain
        string user_id FK
        string thread_id
        string title
        enum status
        datetime last_active_at
    }
    SESSION_TURN_SUMMARY {
        string summary_id PK
        string session_id FK
        int turn_index
        text user_query
        text canonical_query
        text metric_and_plan_summary
        text key_numeric_result
        datetime created_at
    }
    TASK {
        string task_id PK
        string session_id FK
        string domain
        string user_id FK
        string thread_id
        string client_request_id
        text raw_request
        enum task_type
        enum sop_path
        enum status
        string current_node
        string otel_trace_id
        decimal cost_actual
        datetime created_at
    }
    DATA_LOGIC_ASSET {
        string asset_id PK
        string domain
        string name
        text metric_definition
        enum logic_type
        text logic_content
        json source_urns
        json join_graph
        json enum_dict
        string owner
        int version
        enum status
    }
    DELIVERABLE {
        string deliverable_id PK
        string domain
        string asset_id FK
        enum publish_channel
        string adapter_type
        string name
        int version
        enum status
        json external_ref
        json publish_config
    }
    RELEASE_BUNDLE {
        string bundle_id PK
        string domain
        string task_id FK
        string applicant_id
        string approver_id
        enum status
        json bundle_payload
        text review_comment
        datetime created_at
    }
    LLM_PROVIDER {
        string provider_id PK
        string name
        enum protocol
        string base_url
        string encrypted_api_key
        string secret_ref
        enum status
        datetime updated_at
    }
    LLM_MODEL {
        string model_id PK
        string provider_id FK
        string model_name
        enum tier
        int context_window
        json capabilities
        decimal input_price_per_1m
        decimal output_price_per_1m
        boolean enabled
    }
    MODEL_ROUTE_POLICY {
        string policy_id PK
        string graph_node
        string primary_model_id FK
        json fallback_model_ids
        int rpm_limit
        int tpm_limit
        decimal monthly_budget_usd
    }
    ROLE_POLICY {
        string role_id PK
        string role_name
        json allowed_tool_groups
        boolean can_approve_release
        boolean enforce_sod
        enum status
    }
    SECURITY_BLACKLIST {
        string rule_id PK
        string domain
        enum target_type
        string target_pattern
        enum sensitivity_level
        enum action
        enum status
    }
```

### Task 状态机与可观测分工

```mermaid
stateDiagram-v2
    [*] --> submitted
    submitted --> clarifying: 严重歧义追问
    submitted --> matching: 意图明确
    clarifying --> matching: 用户补充
    matching --> drafting: 路径判定完成
    drafting --> validating: SQL/逻辑生成
    validating --> drafting: 校验报错自动修正
    validating --> guardrails_checking: 校验通过
    guardrails_checking --> delivering: 路径A免审直出
    guardrails_checking --> awaiting_release_gate: 路径B/C挂起
    awaiting_release_gate --> delivering: Release Bundle通过
    awaiting_release_gate --> drafting: 驳回自动修改
    awaiting_release_gate --> cancelled: 驳回终止
    delivering --> completed: 发布成功
    completed --> archived: 软归档并写入案例记忆
    archived --> [*]
```

- **全链路每步追踪与 Langfuse 无缝对接（`TracingPort`）**：
  - **记录粒度**：依托 `langchain-core` 原生 `CallbackHandler` + OpenTelemetry（OTel），**自动记录 Agent 执行的每一步**——每个 LangGraph Node 的入参/耗时、每次 LLM 调用的 Prompt/Completion/Token/费用、每次上下文召回命中项、每次 Tool/Skill 调用入出参与报错栈，以及 `interrupt()` 挂起与 `Command(resume=...)` 恢复（通过同一 `session_id` / `trace_id` 串联，跨小时审批不断链）；
  - **零侵入对接 Langfuse**：通过 `TracingPort` 注入 LangGraph `config={"callbacks": [...], "metadata": {"langfuse_session_id": session_id, "langfuse_user_id": user_id}}`——生产环境配置 `OTelLangfuseAdapter`（填入 Key/Host 即可接入 Langfuse / Arize Phoenix / Jaeger），MVP 本地开发默认走 `JsonlFileTracingAdapter` 零外部依赖落盘；
  - **业务库与 Trace 库解耦 + 脱敏红线**：业务库仅存 `TASK.otel_trace_id` 跳转链接、`SKILL_CALL` 与 `AUDIT_LOG`（不存几十 KB 的 Prompt 原文防止 DB 膨胀）；所有 Trace 导出前强制经 **脱敏处理器（Redaction Processor）** 剔除 API Key、数据库凭证与 L3/L4 明文结果。

---

## 5.3 并发治理、容错降级与无状态部署

- **核心并发保护**：
  1. 幂等提交：`UNIQUE(client_request_id)`；
  2. 同会话串行：`LockPort` 锁定 `session_lock:{thread_id}`；
  3. 资产与发布防冲突：`version` 乐观锁 + 资产级发布锁 + Webhook `bundle_id + nonce` 去重。
- **错误分级降级**：
  - LLM 429/5xx：退避重试 2 次 → 切 Fallback 链；
  - SQL 校验报错：错误栈回喂 `draft` 节点自愈（MVP 1 次，生产 3 次）；
  - 外部只读 Adapter 不可达：允许降级提示（如血缘回退至静态解析）；**写发布与安全黑名单校验严禁降级跳过**；
  - 沙箱 OOM/超时：强制 `KILL`，提示收窄时间窗口或降级 `LIMIT`。

```mermaid
flowchart LR
    CLIENT["Portal / 外部上报 / Webhook"] --> LB["负载均衡 LB"]
    LB --> APP["Modular Monolith Pods (MVP) 或 拆分部署 oda-agent + oda-hub Pods"]
    APP --> DB["CheckpointStore & Hub DB (SQLite / Postgres)"]
    APP --> LOCK["LockPort (InMemory / Redis)"]
    APP --> SPI["后台侧 SPI Adapters (按需启用)"]
```

---

## 5.4 开源仓库目录结构（`open-data-agent/`）

```text
open-data-agent/
├── .github/workflows/ci.yml           # GitHub Actions CI（ruff + L1/L2/L3 零 Token 测试）
├── LICENSE                            # Apache-2.0
├── README.md / README_zh.md           # 英文主文档 / 中文文档
├── CONTRIBUTING.md / SECURITY.md      # 贡献与自定义 Adapter 指南 / 安全漏洞披露策略
├── pyproject.toml                     # uv 4 包 Workspace / ruff / mypy / pytest 配置
├── .env.example                       # 环境变量模板（含 ODA_MASTER_KEY / Gemini / Langfuse）
├── .gitignore
├── data_pool/                         # 【MVP 文件数据池】数据源/目录双表/指标/血缘/黑名单/角色 YAML + drafts/
├── scripts/
│   └── seed_demo_warehouse.py         # 一键生成内置电商 Demo SQLite 数仓（3 分钟 Quickstart）
├── docs/                              # 6 篇模块化设计文档与 specs/（12 Golden Cases & 22 场景库）
├── packages/
│   ├── oda-core/                      # 共享领域模型、SPI Protocol 抽象、加密与多方言 SQL AST 护栏（零外部强耦合）
│   ├── oda-hub/                       # 控制面数据池仓储、双表目录防覆盖、意图召回、审批流与 REST 入口
│   ├── oda-agent/                     # LangGraph StateGraph、多方言编译、运行时持久化（禁止直连 oda-hub 存储）
│   └── oda-adapters/                  # 官方可插拔适配器包（SQLite Demo / Mock BI·Batch·Ingestion·Tracing / 生产扩展）
├── skills/                            # 【M3】开放领域技能包（SKILL.md + scripts + references）
├── web/                               # 【M2】User Portal + Release Workbench + Admin Console
└── tests/
    ├── unit/                          # L1 单元测试（加密、No-Delete AST、黑名单、多方言转译）
    ├── contract/                      # L2 SPI 契约测试（Hub 双表隔离/SoD/意图召回、QueryPort/IngestionPort）
    ├── integration/                   # L3 图集成测试（12 Golden Cases、多轮摘要与跨重启 Checkpoint 恢复）
    └── evals/                         # L4 真实模型 22 场景自动化评估集
```
