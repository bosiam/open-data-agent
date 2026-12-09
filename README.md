# Open Data Agent (`open-data-agent`)

中文文档 | [English](README_en.md)

> 面向开源工程标准的企业级大数据 Agent 平台。以 **LangGraph 确定性状态机** 为编排骨架、以 **控制面（`oda-hub`）+ 执行面（Skills → SPI Adapters）双平面解耦** 为核心架构，纯 Python 轻量内核，无需外部重型中间件即可 3 分钟本地起跑。

![Open Data Agent 实时验证演示](docs/assets/demo-verification.gif)

<details>
<summary>▶ 场景演示 1：Agent &amp; Skill 量化评测（Recall@K / 准确率 / Badcase 归因）+ stdio MCP 接入</summary>

![Agent & Skill 量化评测与 MCP 演示](docs/assets/demo-quant-eval.gif)

</details>

<details>
<summary>▶ 场景演示 2：MySQL → ClickHouse 安全数据接入（明文密码拦截脱敏 / L4 剔除）+ 分阶段域审批 Loop（Fail-Fast）</summary>

![安全数据接入与分阶段域审批演示](docs/assets/demo-ingestion-and-staged.gif)

</details>

## 总体架构（双平面解耦 + Pull/Push 双轨血缘）

![Open Data Agent 总体架构图](docs/assets/architecture.svg)

## 核心特性

- **双平面解耦 + 模块化单体**：
  - **控制与上下文面（`oda-hub`）**：统一纳管数据源（业务库 OLTP / 数仓 OLAP / Excel 上传表）、物理镜像与业务覆盖双表目录、静态任务目录（`jobs.yaml`）、指标口径、血缘、黑名单、LLM 分级路由与分域审批流；
  - **数据与执行面（Skills → SPI Adapters）**：Agent 通过 `query_skill`、`ingestion_skill`、`batch_job_skill`、`stream_job_skill`、`bi_skill` 调用可插拔适配器与外部数据系统交互，并回流血缘与资产草稿；
  - `oda-agent` 与 `oda-hub` 物理分包，通过 `HubClient`（`InProcessHubClient` / `HttpHubClient`）支持单机极简运行与后期零改动拆分部署。
- **三路径自适应 SOP + 分阶段域审批 Loop**：
  - **Path A（免审直出）**：支持 `sql_only`（0 次 DB 执行直出过检 SQL）、沙箱查数、**对话内嵌 ECharts 图表（免外部 BI）** 与私有 BI 草稿；
  - **Path B / C（分阶段域审批 `staged` / 合并 `bundled` 可配）**：按 `① 指标治理负责人 → ② 数仓开发/运维 → ③ BI 管理员` 逐级过关，上游驳回立即 Fail-Fast，不触发下游浪费，终审落地后自动衔接出数；内置可配置职责分离（SoD）、OLTP 主库保护、明文密码拦截脱敏与全系统禁止物理删除（No-Delete）。
- **意图驱动召回 + 双轨多方言 SQL + 混合检索演进**：标准指标走 `SemanticPort` 确定性编译防幻觉，开放探索与 DDL/ETL 走 LLM + Dialect Hints；支持 MySQL / ClickHouse / Trino / Spark / Hive / Flink 多方言转译校验；默认内置**内存向量 + BM25 RRF 混合检索**，通过 `VectorIndexPort` SPI 可平滑切换至 `pgvector` 或 Qdrant / Milvus。
- **多模型支持与全链路可观测**：原生支持 **Gemini**、OpenAI、DashScope、DeepSeek 及本地 Ollama/vLLM；基于 `CallbackHandler` + OpenTelemetry 记录每一步执行，零侵入对接 **Langfuse**。

## 3 分钟快速开始

```bash
cd open-data-agent
cp .env.example .env
# 填入 GEMINI_API_KEY（默认 gemini-3.5-flash-lite）/ OPENAI_API_KEY / DASHSCOPE_API_KEY 或本地 OLLAMA_BASE_URL

# 1. 运行 L1/L2/L3 零 Token 确定性测试套件（共 70 项，含 8 条全路径执行轨迹校验）
uv sync --dev
uv run pytest -v

# 2. 运行 Agent & Skill 量化评测集（输出 Recall@K / 准确率 / 护栏精确率 + Badcase 归因报告）
uv run python tests/evals/run_quant_eval.py --write-report docs/engineering/eval-report.md

# 3. 启动轻量 stdio MCP Server（供 Claude Code / Codex / Cursor 等 AI CLI 直连数据池与 Skill）
uv run python scripts/oda_mcp_server.py

# 4. 启动交互式终端对话（自动打印每轮 [Trace <id>] 路径与耗时；支持 --proxy 或在 .env 配置 HTTP_PROXY）
uv run python scripts/oda_cli.py chat --provider gemini
# 交互模式内置指令：/trace [trace_id]（查看可读时间线）| /releases | /approve | /reject | /quit

# 5. 离线查询全路径执行轨迹时间线（人类可读格式）
uv run python scripts/oda_cli.py trace --last 30
uv run python scripts/oda_cli.py trace --trace-id <trace_id>

# 6. 或启动 FastAPI 网关与 Swagger UI（http://127.0.0.1:8000/docs，含 GET /api/admin/traces）
uv run --with uvicorn python scripts/oda_cli.py serve --provider gemini

# 7. 运行 L4 真实 Gemini 开放式评测集（中英文口语、多轮追问、明细含指标、安全与审批）
uv run python tests/evals/run_live_eval.py
```

## 验证基线与实测结果

| 测试层级 | 覆盖范围 | 验证结果 |
|---|---|---|
| **L1 单元测试** | Fernet 加密脱敏、No-Delete SQL AST、黑名单、MySQL→ClickHouse DDL 映射、多档模型路由、Prompt 模板、`IntentType` 路由覆盖与反硬编码 AST 门禁 | ✅ **13/13 PASSED**（0 Token） |
| **L2 SPI 契约** | `YamlFileHubRepository` 双表防覆盖、`drift_warning`、禁删、SoD、`HybridRrfRetriever`（向量+BM25 RRF）、`SkillRegistryPort`、`OdaMcpServer` | ✅ **12/12 PASSED**（0 Token） |
| **L3 图与网关集成** | 全部 **12 个黄金验收用例（`GC-01`–`GC-12`）** + 8 条全路径轨迹验证（含 `META_QA` / `CHITCHAT` / 分阶段审批 / 短路拦截）+ MySQL→CK 接入 + Spark/Flink/Hive `sql_only` + 免 BI 内嵌图表 + FastAPI `/api/admin/traces` | ✅ **45/45 PASSED**（0 Token） |
| **量化评测集（Eval）** | `Context Recall@K` (100%, 0 泄漏)、SQL/路由准确率 (100%)、护栏拦截率 (100%)、Skill 路由准确率 (100%) + Badcase 归因（[eval-report.md](docs/engineering/eval-report.md)） | ✅ **15/15 PASSED**（0 Token） |
| **L4 真实模型评测** | 真实 **`gemini-3.5-flash-lite`**：中英文口语查数、明细含指标过滤、开放式多轮追问、安全与 SoD 审批 | ✅ **8/8 PASSED** |

## AI-Native 工程纪律与可复用资产沉淀

- **CLI 协同规范与 4 道机器门禁**：[AGENTS_zh.md](AGENTS_zh.md)（Claude Code / Codex 自治开发契约）+ Red-First TDD + 独立只读 Reviewer 审查；
- **可追溯验收与 Badcase 闭环**：[docs/engineering/eval-report.md](docs/engineering/eval-report.md)（量化指标 + `BC-01`~`BC-04` Badcase 根因下沉）与 [docs/engineering/harness-changelog.md](docs/engineering/harness-changelog.md)；
- **可复用领域 Skill 与 MCP**：[skills/sql-quality-review/SKILL.md](skills/sql-quality-review/SKILL.md)（粒度/去重/分区审查）、[skills/metric-reconciliation/SKILL.md](skills/metric-reconciliation/SKILL.md)（看板与底层口径对账）、[scripts/oda_mcp_server.py](scripts/oda_mcp_server.py)（JSON-RPC 2.0 stdio MCP）。

## 版本边界与路线图

- **`v0.1.0`（已发布）**：四包模块化单体、YAML 数据池 + SQLite 运行时持久化、LangGraph `StateGraph`、多方言 `sqlglot` L1 护栏、交互式 CLI 与 FastAPI 网关、支持 Gemini / OpenAI / DashScope / DeepSeek / Ollama。
- **`v0.2`（进行中）**：✅ 已完成 Mock MySQL→ClickHouse 接入、`jobs.yaml`、`sql_only`、分阶段域审批 Loop 与免 BI 内嵌图表；后续推进 Excel/CSV 上传自动落表、`SqlAlchemyHubRepository`（Postgres）+ Web 管理后台与指标 API 网关。
- **`v0.3` / `v1.0`（规划中）**：生产级 `IngestionPort` / `SchedulerPort` 适配器、异动并行诊断子图（`Subgraph + Send`）、热插拔 `SKILL.md` 行业技能包。

## 目录结构速览

- `packages/oda-core/`：公共领域模型、SPI `Protocol` 契约、Fernet 密钥加密与多方言 `sqlglot` AST 护栏（零厂商耦合）。
- `packages/oda-hub/`：控制与上下文面（`YamlFileHubRepository`、`InProcessHubClient`、意图驱动召回、双角色与 SoD 审批流、FastAPI 网关）。
- `packages/oda-agent/`：LangGraph `StateGraph` 编排内核、双轨多方言 SQL 编译、分阶段域审批与 SQLite 运行时持久化（严禁直连 `oda-hub` 存储）。
- `packages/oda-adapters/`：可插拔 SPI 适配器（`SqliteQueryAdapter`、`MockMySqlCatalogAdapter`、`MockBIAdapter`、`MockBatchAdapter`、`MockIngestionAdapter`、`JsonlFileTracingAdapter`）。
- `data_pool/`：MVP YAML 元数据池（数据源、目录双表、任务目录、指标、血缘、黑名单、角色）及 `drafts/` 草稿隔离目录。
- `scripts/`：内置电商 Demo SQLite 数仓生成脚本（`seed_demo_warehouse.py`）与交互式 CLI（`oda_cli.py`）。
- `tests/`：L1 单元测试、L2 SPI 契约测试、L3 图与网关集成测试与 L4 真实模型 Eval。

## 文档导航

- 完整模块化设计文档（含 11 张统一暗色 SVG 架构/流程图）：[docs/README.md](docs/README.md)
- 12 个黄金验收用例与分层测试金字塔：[docs/specs/mvp-v0.1-golden-cases.md](docs/specs/mvp-v0.1-golden-cases.md)
- AI-Native 自治开发指南：[AGENTS_zh.md](AGENTS_zh.md) ｜ [AGENTS.md](AGENTS.md)
- 贡献指南与自定义 Adapter 开发：[CONTRIBUTING.md](CONTRIBUTING.md)
- 安全策略与漏洞披露：[SECURITY.md](SECURITY.md)

## 开源协议

本项目采用 [Apache-2.0](LICENSE) 开源协议。
