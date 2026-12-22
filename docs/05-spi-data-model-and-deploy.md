# 05. SPI 接口矩阵、数据模型与部署规范

> 上一篇：[04. 审批门禁、安全与记忆体系](04-governance-and-memory.md) ｜ 下一篇：[06. MVP 简化边界与迭代计划](06-mvp-roadmap.md)

---

## 5.1 全模块 SPI 抽象矩阵（接口与实现彻底解耦）

控制面能力收口于 `oda-hub`，执行面能力由 Agent Skills 通过 SPI 接口层调用外部数据系统；`oda-core` 与 `oda-agent` 严禁直接 `import` 右侧任何具体外部实现：

| 模块域 | SPI 接口（`Port`） | 核心抽象方法与契约 | 官方默认 / 参考实现 | 可自由替换的其他实现 |
|---|---|---|---|---|
| **Agent↔后台** | `HubClient` | `recall_context()`、`list_metrics()`、`list_physical_mirrors()`、`upsert_metric_draft()`、`promote_metric_draft()`、`submit_release_bundle()`、`sync_physical_mirror()` | `InProcessHubClient`（MVP 单进程） | `HttpHubClient`（拆分部署）/ MCP Server |
| **后台数据池仓储** | `HubRepository` | `load_catalog()`、`load_metrics()`、`load_policies()`、`save_draft()`、`commit_release()` | `YamlFileHubRepository`（MVP 文件池） | `SqlAlchemyHubRepository`（SQLite / Postgres DB） |
| **目录与凭证** | `CatalogPort` + `CredentialPort` | `sync_physical_tables()`、`get_sample(urn)`、`vend_credentials(urn)` | `BuiltinCatalogPool` / `GravitinoAdapter` | DataHub / Unity Catalog / Hive Metastore / Mock |
| **血缘关系** | `LineagePort` | `get_lineage(urn, depth)`、`check_upstream_readiness()`、`emit_lineage(event)` | `SqlglotStaticLineage` / `OpenLineageMarquezAdapter` | DataHub Lineage / Apache Atlas / `NoopLineage` |
| **语义翻译** | `SemanticPort` | `resolve_metric(name, domain)`、`compile_query(ast, dialect)` | `BuiltinSemanticAdapter` | Cube Core / dbt MetricFlow |
| **SQL 校验转译** | `SqlEnginePort` | `validate_safe(sql, dialect, allowed_statements)`（正向语句白名单 + `ColumnDef` 敏感列扫描）、`transpile(sql, read, write)` | `SqlglotValidator`（L1）+ `CalciteSidecar`（L2 可选） | 引擎原生 Dry-Run / 自定义方言校验器 |
| **声明式规则引擎** | `PolicyEnginePort` | `resolve_effective_policy()`、`compute_global_time_range_ceiling()`、`evaluate_semantic()`、`evaluate_sql_ast()` | `DefaultPolicyEngine`（`oda_core.policy`，消费 `governance_rules.yaml`） | OPA（Open Policy Agent）/ 企业自研规则引擎 |
| **数仓查询引擎** | `QueryPort` | `explain_sql(sql, dialect)`、`execute_readonly(sql, limit)` | `SqliteQueryAdapter` / `DuckDBAdapter` / `TrinoAdapter` | MySQL / ClickHouse / StarRocks / Doris |
| **异构数据接入** | `IngestionPort` | `generate_sync_spec(src, dst)`、`submit_draft_sync()`、`publish_sync()`、`get_sync_status()` | `MockIngestionAdapter` / `SeaTunnelAdapter` | DataX / Flink CDC / Airbyte / Spark JDBC |
| **离线批处理** | `BatchComputePort` | `explain_sql()`、`submit_draft_job()`、`publish_job()`、`get_job_status()` | `MockBatchAdapter` / `SparkAdapter` | Hive / MaxCompute / Snowflake |
| **实时流计算** | `StreamComputePort` | `validate_flink_sql()`、`submit_draft_stream()`、`publish_stream()`、`get_lag_status()` | `MockStreamAdapter` / `DinkyFlinkAdapter` | Flink SQL Gateway / Kafka Streams |
| **任务调度** | `SchedulerPort` | `create_workflow_draft()`、`check_conflict()`、`online_workflow()` | `DolphinSchedulerAdapter` | Airflow / Dagster / Temporal |
| **BI 可视化** | `BIPort` | `sync_dataset()`、`create_draft_dashboard()`、`publish_dashboard()` | `MockBIAdapter` / `SupersetBIAdapter` | Metabase / Lightdash / Grafana / 自研 BI |
| **执行沙箱** | `SandboxPort` | `run_readonly_sql()`、`run_python()` | `ReadonlyQuerySandbox` + `DockerPythonSandbox` | K8s Ephemeral Pod / gVisor / DuckDB |
| **模型路由** | `ModelRouterPort` | `get_chat_model(node)`、`embed()`、`rerank()`、`probe()` | `BuiltinLangChainRouter` / `LiteLLMAdapter` | vLLM Direct / 企业 AI Gateway |
| **向量与混合检索** | `EmbeddingPort` + `VectorIndexPort` | `embed(texts)`、`upsert(doc_id, text, vector)`、`search(query_vector, top_k, allowed_ids)` | `HashEmbeddingAdapter` + `InMemoryVectorIndex` + `HybridRrfRetriever`（BM25+向量 RRF） | `PgVectorIndexAdapter` / Qdrant / Milvus / OpenAI·BGE Embedding |
| **领域技能包** | `SkillRegistryPort` | `list_skill_summaries()`、`match_skills(query)`、`load_skill(skill_id)` | `LocalFilesystemSkillAdapter` | Git / S3 远程 Skill 仓库 |
| **审批与通知** | `ApprovalPort` + `NotificationPort` | `create_approval(bundle)`、`send_card(target, payload)` | `BuiltinWorkbenchApproval` + `WebhookNotifier` | 外部审批 API / Jira / 飞书 / 企微 / Slack |
| **存储与锁** | `CheckpointStore` / `MemoryStore` / `LockPort` | LangGraph `BaseCheckpointSaver`、`BaseStore`、`acquire(key, ttl)` | MVP SQLite+InMemory / 生产 Postgres+Redis | Qdrant / OpenSearch / Etcd |
| **可观测追踪** | `TracingPort`（OTel 标准） | 标准 OTel Span 导出与 Trace URL 解析 | `OtlpTracingAdapter`（默认直连 Arize Phoenix，兼通 OTLP）+ `JsonlFileTracingAdapter` | Langfuse v3 / Jaeger / Grafana Tempo |

---

## 5.2 核心数据模型（ER 域视图 · 厂商中立 + 双表目录隔离）

![核心数据模型 ER 域视图](assets/data-model-er.svg)

### Task 状态机与可观测分工

```mermaid
stateDiagram-v2
    direction LR
    [*] --> in_progress: 发起任务 (intake)
    in_progress --> awaiting_input: clarify / bind_datasource / release_gate interrupt
    awaiting_input --> in_progress: Command(resume) 恢复执行
    in_progress --> completed: 查询 / sql_only / 审批发布完成
    in_progress --> rejected: 安全门禁拦截 / 审批驳回超限
    in_progress --> failed: 执行引擎或受限源硬报错

    state "ReleaseBundle 审批状态机 (ReleaseStatus)" as RB {
        [*] --> pending: submit_release_bundle
        pending --> approved: Admin 审批通过 (SoD)
        pending --> rejected: Admin 驳回
        approved --> archived: 软归档 (No Physical Delete)
        rejected --> archived: 软归档
    }
```

- **两套可观测体系的职责边界（内嵌全路径轨迹 vs 外部 OTLP / Arize Phoenix）**：
  - **1. 平台内嵌执行轨迹（`_wrap_node` → `execution_trace` + `oda_traces.jsonl`）**：覆盖全部 15 个图节点（零漏点），自动记录每次问答的**节点序列（`execution_path`）、单步耗时（`latency_ms`）、结果态（`ok` / `blocked` / `interrupted` / `error`）与人类可读摘要**，同步返回给 `ChatResponse`、CLI 与 0-Token CI 路径断言测试；**绝不存几十 KB 的 Prompt 原文**。
  - **2. 外部 OTLP 深度可观测（`OtlpTracingAdapter`，默认直连 Arize Phoenix）**：在 `build_runtime()` 中按 `PHOENIX_COLLECTOR_ENDPOINT` / `OTEL_EXPORTER_OTLP_ENDPOINT` 自动装配，基于 OpenTelemetry OTLP/HTTP 与 `openinference-instrumentation-langchain` 自动采集完整 LangGraph 嵌套 Span 树、Prompt/Completion 原文与 Token 耗时（同协议兼通 Langfuse v3 / Jaeger / Grafana Tempo）；未安装 `observability` 可选依赖或 Collector 不可达时 **Fail-Open** 静默退回本地 JSONL，不阻塞主流程。
  - **脱敏红线**：所有 Trace 写入 `oda_traces.jsonl` 或导出至 OTLP/Phoenix 前强制经 `redact_sensitive()` 剔除 API Key 与明文密码（含带引号及无引号 `password=` / `passwd=` / `pwd=`）。

#### 人类可读日志查询方法

1. **CLI 一键查询（推荐，输出对齐的 ASCII 时间线）**：
   ```bash
   # 查看最近 30 条执行 Span（含节点、状态、单步耗时与人类可读摘要）
   uv run python scripts/oda_cli.py trace --last 30

   # 按单次问答 trace_id 精确定位全路径（跨 interrupt/resume 不断链）
   uv run python scripts/oda_cli.py trace --trace-id trace_xxxxxxxxxx

   # 按会话 session_id 查看多轮完整执行轨迹
   uv run python scripts/oda_cli.py trace --session-id cli_xxxxxxxx
   ```
   输出示例：
   ```text
   Trace: trace_path_a | Session: s_tr_1 | Steps: 8 | Total: 14.2 ms
   -----------------------------------------------------------------
    1. [OK   ] intake               (   0.3 ms) | intent=data_query sql_only=False inline_chart=False
    2. [OK   ] query_enhance        (   0.4 ms) | canonical=查 2026-12-08 DAU
    3. [OK   ] context_match        (   4.1 ms) | metrics=1 tables=1 lineage=0
    4. [OK   ] complexity_check     (   0.6 ms) | path=PATH_A dialect=sqlite stage=none
    5. [OK   ] compile_or_draft     (   0.8 ms) | ddl=False sql=True bi=False
    6. [OK   ] guardrails           (   5.2 ms) | PASS dialect=sqlite
    7. [OK   ] execute_and_deliver  (   1.9 ms) | rows=7 ok=True deliv=completed
    8. [OK   ] archive_memory       (   0.9 ms) | ok
   ```
2. **FastAPI 接口查询**：
   - `POST /api/chat` 响应中直接返回 `trace_id`、`execution_path`（节点列表）与 `execution_trace`（每步详情）；
   - `GET /api/admin/traces?trace_id=<id>&limit=50`（或 `session_id=<id>`）返回结构化 `entries` 及可直接展示的 `timeline` 文本。
3. **命令行直接检索 `oda_traces.jsonl`（Linux / WSL）**：
   ```bash
   # 筛选所有被安全护栏拦截（BLOCK）或挂起（PAUSE）的步骤
   jq -r 'select(.payload.outcome=="blocked" or .payload.outcome=="interrupted") | "\(.timestamp) [\(.payload.outcome)] \(.trace_id) \(.node): \(.payload.summary)"' oda_traces.jsonl
   ```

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

![无状态部署拓扑图](assets/deployment-topology.svg)

---

## 5.4 开源仓库目录结构（`open-data-agent/`）

```text
open-data-agent/
├── .github/workflows/ci.yml           # GitHub Actions CI（ruff + mypy + L1/L2/L3 零 Token 测试）
├── AGENTS.md / AGENTS_zh.md           # 仓库协作与门禁约定（面向 AI 编程工具，中英同步）
├── LICENSE                            # Apache-2.0
├── README.md / README_en.md           # 中文主文档 / 英文文档
├── CONTRIBUTING.md / SECURITY.md      # 贡献与自定义 Adapter 指南 / 安全漏洞披露策略
├── pyproject.toml                     # uv 4 包 Workspace / ruff (含 Bandit S & C901) / mypy / pytest
├── .env.example                       # 环境变量模板（含 ODA_MASTER_KEY / Gemini / Langfuse）
├── .gitignore
├── data_pool/                         # 【MVP 文件数据池】数据源/目录双表/指标/血缘/黑名单/角色 YAML + drafts/
├── scripts/
│   ├── seed_demo_warehouse.py         # 一键生成内置电商 Demo SQLite 数仓（3 分钟 Quickstart）
│   ├── oda_cli.py                     # 交互式 CLI（chat / serve / trace）、/trace 与代理支持
│   ├── oda_mcp_server.py              # 轻量 stdio MCP Server（JSON-RPC 2.0）
│   └── checks/                        # 自定义仓库/提交门禁（run_all.py 统一入口 + check_*.py）
├── docs/
│   ├── assets/                        # 架构/流程图（SVG）与场景演示录屏（GIF）
│   ├── engineering/                   # eval-report.md（量化评测与 Badcase）& harness-changelog.md
│   └── specs/                         # 12 Golden Cases & 22 业务场景库
├── packages/
│   ├── oda-core/                      # 共享领域模型、SPI Protocol 抽象、加密与多方言 SQL AST 护栏（零厂商耦合）
│   ├── oda-hub/                       # 控制面数据池仓储、双表目录防覆盖、混合检索、审批流与 FastAPI 网关
│   ├── oda-agent/                     # LangGraph StateGraph 装配壳（graph.py）、state/routing/offline_fallback 与 nodes/*（禁止直连 oda-hub）
│   └── oda-adapters/                  # 可插拔适配器包（SQLite Demo / Mock BI·Batch·Ingestion·Tracing / 生产扩展）
├── skills/                            # 可复用数据领域技能包（sql-quality-review / metric-reconciliation）
├── web/                               # 【M2 规划】User Portal + Release Workbench + Admin Console
└── tests/
    ├── unit/                          # L1 单元测试（加密、No-Delete AST、黑名单、反硬编码与 IntentType 覆盖门禁）
    ├── contract/                      # L2 SPI 契约测试（Hub 双表隔离/SoD/混合检索、SkillRegistry、MCP Server）
    ├── integration/                   # L3 图与网关集成测试（12 Golden Cases、8 条路径轨迹断言、FastAPI、Checkpoint）
    └── evals/                         # 0-Token 量化评测（run_quant_eval.py）& L4 真实模型评测（run_live_eval.py）
```
