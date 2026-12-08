# Open Data Agent (`open-data-agent`)

中文文档 | [English](README_en.md)

> 面向开源工程标准的企业级大数据 Agent 平台。以 **LangGraph 确定性状态机** 为编排骨架、以 **控制面（`oda-hub`）+ 执行面（Skills → SPI Adapters）双平面解耦** 为核心架构，零向量库、零 JVM 即可 3 分钟本地起跑。

![Open Data Agent 实时验证演示](docs/assets/demo-verification.gif)

## 核心特性

- **双平面解耦 + 模块化单体**：
  - **控制与上下文面（`oda-hub`）**：统一纳管数据源（业务库 OLTP / 数仓 OLAP / Excel 上传表）、物理镜像与业务覆盖双表目录、静态任务目录（`jobs.yaml`）、指标口径、血缘、黑名单、LLM 分级路由与分域审批流；
  - **数据与执行面（Skills → SPI Adapters）**：Agent 通过 `query_skill`、`ingestion_skill`、`batch_job_skill`、`stream_job_skill`、`bi_skill` 调用可插拔适配器与外部数据系统交互，并回流血缘与资产草稿；
  - `oda-agent` 与 `oda-hub` 物理分包，通过 `HubClient`（`InProcessHubClient` / `HttpHubClient`）支持单机极简运行与后期零改动拆分部署。
- **三路径自适应 SOP + 分阶段域审批 Loop**：
  - **Path A（免审直出）**：支持 `sql_only`（0 次 DB 执行直出过检 SQL）、沙箱查数、**对话内嵌 ECharts 图表（免外部 BI）** 与私有 BI 草稿；
  - **Path B / C（分阶段域审批 `staged` / 合并 `bundled` 可配）**：按 `① 指标治理负责人 → ② 数仓开发/运维 → ③ BI 管理员` 逐级过关，上游驳回立即 Fail-Fast，不触发下游浪费，终审落地后自动衔接出数；内置可配置职责分离（SoD）、OLTP 主库保护、明文密码拦截脱敏与全系统禁止物理删除（No-Delete）。
- **意图驱动召回 + 双轨多方言 SQL + 3 级检索演进**：标准指标走 `SemanticPort` 确定性编译防幻觉，开放探索与 DDL/ETL 走 LLM + Dialect Hints；支持 MySQL / ClickHouse / Trino / Spark / Hive / Flink 多方言转译校验；MVP 零向量库（Level 0 BM25 + 别名）平滑演进至 `pgvector` 与独立向量库。
- **多模型支持与全链路可观测**：原生支持 **Gemini**、OpenAI、DashScope、DeepSeek 及本地 Ollama/vLLM；基于 `CallbackHandler` + OpenTelemetry 记录每一步执行，零侵入对接 **Langfuse**。

## 3 分钟快速开始

```bash
cd open-data-agent
cp .env.example .env
# 填入 GEMINI_API_KEY（默认 gemini-3.5-flash-lite）/ OPENAI_API_KEY / DASHSCOPE_API_KEY 或本地 OLLAMA_BASE_URL

# 1. 运行 L1/L2/L3 零 Token 确定性测试套件（共 40 项）
uv sync --dev
uv run pytest -v

# 2. 启动交互式终端对话（自动生成本地 demo_warehouse.db）
uv run python scripts/oda_cli.py chat --provider gemini

# 3. 或启动 FastAPI 网关与 Swagger UI（http://127.0.0.1:8000/docs）
uv run --with uvicorn python scripts/oda_cli.py serve --provider gemini

# 4. 运行 L4 真实 Gemini 开放式评测集（中英文口语、多轮追问、明细含指标、安全与审批）
uv run python tests/evals/run_live_eval.py
```

## 验证基线与实测结果

| 测试层级 | 覆盖范围 | 验证结果 |
|---|---|---|
| **L1 单元测试** | Fernet 加密脱敏、No-Delete SQL AST、黑名单、MySQL→ClickHouse DDL 映射、AST 架构边界校验 | ✅ **9/9 PASSED**（0 Token） |
| **L2 SPI 契约** | `YamlFileHubRepository` 双表防覆盖与 `drift_warning`、禁删、SoD、`QueryPort`、`IngestionPort` | ✅ **7/7 PASSED**（0 Token） |
| **L3 图与网关集成** | 全部 **12 个黄金验收用例（`GC-01`–`GC-12`）** + MySQL→CK 接入 + `sql_only` + 分阶段域审批 Loop + 免 BI 内嵌图表 + FastAPI 网关 | ✅ **24/24 PASSED**（0 Token） |
| **L4 真实模型评测** | 真实 **`gemini-3.5-flash-lite`**：中英文口语查数、明细含指标过滤、开放式多轮追问、安全与 SoD 审批 | ✅ **8/8 PASSED** |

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
