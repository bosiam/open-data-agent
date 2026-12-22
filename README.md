# Open Data Agent (`open-data-agent`)

中文文档 | [English](README_en.md)

<p>
  <img src="https://img.shields.io/badge/L1--L3%20Tests-82%2F82%20PASSED-2ea44f?style=flat" alt="Tests" />
  <img src="https://img.shields.io/badge/Quant%20Eval-15%2F15%20%28100%25%29-2ea44f?style=flat" alt="Quant Eval" />
  <img src="https://img.shields.io/badge/Live%20Gemini%20Eval-8%2F8%20PASSED-0969da?style=flat" alt="Live Gemini Eval" />
  <img src="https://img.shields.io/badge/Blacklist%20Leak-0%25-2ea44f?style=flat" alt="Security" />
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776ab?style=flat" alt="Python" />
  <img src="https://img.shields.io/badge/License-Apache--2.0-blue?style=flat" alt="License" />
</p>

> **面向企业级生产治理的开源数据智能体平台** —— 解决传统 Text-to-SQL 方案中 **口径漂移、重查受限业务库、敏感列/密码泄漏、审批越权与黑盒难排障** 五大落地死穴。
> 基于 **LangGraph 确定性状态机** + **控制面（`oda-hub`）/ 执行面（Skills → SPI Adapters）双平面解耦**，纯 Python 轻量内核，无需重型中间件，3 分钟本地可跑通完整测试、量化评测与交互式 CLI。

---

## 生产级设计：如何解决企业数据 Agent 的五大核心难题

| 核心难题 | 传统纯 LLM 方案的局限 | Open Data Agent 架构方案 |
|---|---|---|
| **口径一致性** | 每次自由生成 SQL，同一指标跨轮次容易口径漂移 | **双轨编译**：标准指标走确定性编译（0 幻觉），开放查数与 DDL/ETL 走 `tier_sql` + 方言提示 + L1 AST 护栏 |
| **生产安全边界** | 依赖提示词软约束，存在误删表、越权查敏感列、无节制全表扫描风险 | **声明式规则引擎三段式策略关卡**（`governance_rules.yaml` + `PolicyEnginePort`）：全局天花板语义短路 → 表级/数据源级前置校验（配额 `specific_wins`、黑名单 `tighten_only`）→ AST 终检（禁删、禁 `SELECT *`、禁笛卡尔积、LIMIT 自动裁剪、1 次 `FEEDBACK_RETRY`） |
| **资产变更治理** | 问答直接写生产或缺乏分域审批职责分离 | **分阶段域审批 Loop（Fail-Fast + SoD）**：`metric_owner → data_eng_owner → bi_owner` 逐级过审，上游驳回即止 |
| **全链路可观测** | 执行链路黑盒，路由、延迟与报错难以定位 | **全节点轨迹监控**：每轮输出 `[Trace <id>]` 路径与耗时，支持 `/trace` 可读时间线与 **Langfuse** 零侵入对接 |
| **量化评测与防回归** | 缺乏客观评测指标与 Badcase 回归闭环 | **四层验证金字塔**：82 项 0-Token 确定性测试（全路径轨迹 + 策略引擎关卡 + 状态机文档一致性门禁 + AST 架构边界 + 跨行业域泛化）+ 15 项量化评测 + `BC-01`~`BC-05` 闭环 |

---

## 核心能力实景演示

### 1. Agent & Skill 量化评测（Recall@K / 准确率 / Badcase 归因）+ stdio MCP 接入

![Agent & Skill 量化评测与 MCP 演示](docs/assets/demo-quant-eval.gif)

### 2. MySQL → ClickHouse 安全数据接入（明文密码脱敏 / L4 剔除）+ 分阶段域审批 Loop

![安全数据接入与分阶段域审批演示](docs/assets/demo-ingestion-and-staged.gif)

### 3. 全路径执行轨迹（CLI `/trace` 与 `GET /api/admin/traces` 人类可读输出）

```text
You> 看一下现在有哪些指标
  [Trace trace_2233253b09] intake -> query_enhance -> context_match -> deliver_meta_qa -> archive_memory (558.2 ms)

You> /trace
Trace: trace_2233253b09 | Session: cli_69eb0aba | Steps: 5 | Total: 558.2 ms
----------------------------------------------------------------------------
   1. [OK   ] intake               (  93.0 ms) | intent=meta_qa sql_only=False inline_chart=False
   2. [OK   ] query_enhance        (  11.2 ms) | canonical=看一下现在有哪些指标
   3. [OK   ] context_match        ( 358.6 ms) | metrics=3 tables=3 lineage=3
   4. [OK   ] deliver_meta_qa      (   0.1 ms) | meta_qa metrics=3 tables=3 sources=3
   5. [OK   ] archive_memory       (  95.4 ms) | ok
```

<details>
<summary>▶ 更多演示：端到端交互式查数与 L4 真实 Gemini 验证录屏</summary>

![Open Data Agent 实时验证演示](docs/assets/demo-verification.gif)

</details>

---

## 系统架构与四大执行通道

### 总体架构：控制面与执行面双平面解耦（模块化单体 → 零改动拆分）

![Open Data Agent 总体架构图](docs/assets/architecture.svg)

### 执行编排：4 大标准通道（Lane 0~3）+ 分阶段域审批闭环

- **Lane 0（`CHITCHAT` 纯对话与帮助）**：`intake → deliver_chitchat → archive_memory`（0 目录 / 0 DB）
- **Lane 1（`META_QA` 元数据与目录盘点）**：`intake → query_enhance → context_match → deliver_meta_qa → archive_memory`（脱敏目录/指标/数据源/血缘/任务直出，0 SQL）
- **Lane 2（Path A 只读数据消费）**：标准查数 / **免 BI 内嵌 ECharts 图表** / **Spark·Flink·Hive·CK `sql_only` 直出**（免审批）
- **Lane 3（Path B/C 生产资产变更）**：指标 / 建表 / 作业 / 公共 BI，按域分阶段审批（`staged` / `bundled` 可配）并自动衔接出数

```mermaid
flowchart TD
    START(["START"]) --> intake["1. intake (Code 脱敏 + tier_fast 意图)"]
    intake -->|blocked| blocked_refusal["14. blocked_refusal (0 DB 硬拦截)"]
    intake -->|chitchat / anomaly| deliver_chitchat["2. deliver_chitchat (Lane 0)"]
    intake -->|continue| query_enhance["3. query_enhance (指代消解 + Gate 1 全局天花板)"]
    deliver_chitchat --> archive_memory["15. archive_memory (SQLite 落盘)"]
    query_enhance -->|Gate 1 blocked| blocked_refusal
    query_enhance -->|clarify| clarify["4. clarify (Human interrupt)"]
    query_enhance -->|match| context_match["5. context_match (RRF 召回 + 黑名单剔除)"]
    clarify --> context_match
    context_match -->|blocked| blocked_refusal
    context_match -->|meta_qa| deliver_meta_qa["6. deliver_meta_qa (Lane 1 元数据问答)"]
    context_match -->|check| complexity_check["7. complexity_check (Gate 2 表级策略 + 路径规划)"]
    deliver_meta_qa --> archive_memory
    complexity_check -->|Gate 2 blocked| blocked_refusal
    complexity_check -->|draft| compile_or_draft["8. compile_or_draft (双轨编译 / tier_sql)"]
    compile_or_draft --> guardrails["9. guardrails (Gate 3 声明式 AST 策略引擎)"]
    guardrails -->|blocked| blocked_refusal
    guardrails -.->|FEEDBACK_RETRY <=1| compile_or_draft
    guardrails -->|sql_only / 方言不兼容| deliver_sql_only["10. deliver_sql_only (Lane 2)"]
    guardrails -->|execute| execute_and_deliver["11. execute_and_deliver (沙箱 + ECharts)"]
    guardrails -->|Path B/C| release_gate["12. release_gate (域 Owner + SoD)"]
    release_gate -->|approve| atomic_commit["13. atomic_commit (原子落盘)"]
    release_gate -.->|reject / revise| compile_or_draft
    release_gate -->|cancel| archive_memory
    atomic_commit -.->|next_stage| compile_or_draft
    atomic_commit -->|execute| execute_and_deliver
    atomic_commit -->|archive| archive_memory
    deliver_sql_only --> archive_memory
    execute_and_deliver --> archive_memory
    blocked_refusal --> archive_memory
    archive_memory --> END(["END"])
```

---

## 关键工程决策与真实 Badcase 闭环

| 工程问题 / Badcase | 根因分析 | 落地决策与机器防呆门禁 |
|---|---|---|
| **为什么不强绑外部向量库？** | MVP 阶段引入重型向量库会拉高部署门槛，而纯关键词召回容易漏语义 | 内置 **内存向量 + BM25 RRF 混合检索**（`HybridRrfRetriever`），通过 `VectorIndexPort` SPI 可平滑切换 `pgvector` / Qdrant / Milvus |
| **如何防止代码里写死业务表名与枚举？** | 快速原型极易把演示表名/大区枚举硬编码进编排内核，失去通用性 | 提取 `compiler.py` 与版本化 `prompts/*.md`，在 L1 增加 **AST 反硬编码门禁**与 **`IntentType` 路由覆盖门禁** |
| **`BC-01` 明文密码拦截后仍落盘记忆** | 入口拦截后 `archive_memory` 直接读取原始 `raw_query` 写入 SQLite | 拦截瞬间覆写 `raw_query=[REDACTED_PLAINTEXT_SECRET]` + 新增 L3 SQLite 落库校验断言 |
| **`BC-02 / BC-03 / BC-04` 状态机边界漏判** | 分阶段审批空 SQL 豁免过宽、BI 终审后二次建草稿、挂起态响应漂移 | 全部下沉为确定性回归用例与 8 条节点序列轨迹断言，详见 [eval-report.md](docs/engineering/eval-report.md) |

---

## 3 分钟快速开始

### A. 1 分钟离线验收（零 API Key、零 Token）

```bash
cd open-data-agent
uv sync --dev

# 1. 运行 82 项 L1/L2/L3 自动化测试（含 12 个黄金用例、策略引擎关卡、状态机图一致性门禁、全路径轨迹与 AST 架构边界）
uv run pytest -q

# 2. 运行 15 项 Agent & Skill 量化评测并生成 Badcase 归因报告
uv run python tests/evals/run_quant_eval.py --write-report docs/engineering/eval-report.md
```

### B. 交互体验（CLI + `/trace` + MCP + FastAPI）

```bash
cp .env.example .env
# 在 .env 中填入 GEMINI_API_KEY（或 OPENAI / DASHSCOPE / DEEPSEEK / OLLAMA），按需配置 HTTP_PROXY

# 3. 启动交互式 CLI（每轮自动打印 [Trace <id>]；内置 /trace、/releases、/approve、/reject）
uv run python scripts/oda_cli.py chat --provider gemini
# 如需代理：uv run python scripts/oda_cli.py chat --provider gemini --proxy http://127.0.0.1:7897

# 4. 离线查询人类可读执行时间线
uv run python scripts/oda_cli.py trace --last 30

# 5. 启动 stdio MCP Server（供 Claude Code / Codex / Cursor 直连数据池与 Skill）
uv run python scripts/oda_mcp_server.py

# 6. 启动 FastAPI 网关与 Swagger UI（http://127.0.0.1:8000/docs，含 GET /api/admin/traces）
uv run --with uvicorn python scripts/oda_cli.py serve --provider gemini

# 7. （可选）接入轻量开源 Arize Phoenix 链路监控（OTLP/HTTP，http://localhost:6006）
uv sync --extra observability && PHOENIX_ENABLE_AUTH=false uvx --from arize-phoenix phoenix serve
# 在 .env 中设置 PHOENIX_COLLECTOR_ENDPOINT=http://localhost:6006/v1/traces 即可自动上报（本地开发关鉴权防 401）
```

---

## 验证基线与实测结果

| 测试层级 | 覆盖范围 | 复现命令 |
|---|---|---|
| **L1 单元测试** | Fernet 加密脱敏、No-Delete SQL AST 与正向语句白名单（`SELECT` / `CREATE_TABLE` / `EXPRESSION` + `ColumnDef` 敏感列）、黑名单、MySQL→ClickHouse DDL 映射、多档模型路由、Prompt 模板、`IntentType` 行为路由、`SpyChatModel`（`tier_fast` JSON / `meta_qa` / `chitchat` / `CANNOT_ANSWER`）、默认数据源与引擎方言兼容护栏、声明式规则引擎、跨行业（物流域）泛化、状态机文档同步、单文件行数上限与 AST 正则白名单门禁 | `uv run pytest tests/unit -q`（0 Token） |
| **L2 SPI 契约** | `YamlFileHubRepository` 双表防覆盖、`drift_warning`、禁删、insert-only 指标晋升幂等、SoD、`HybridRrfRetriever`（向量+BM25 RRF）、`SkillRegistryPort`、`OdaMcpServer` | `uv run pytest tests/contract -q`（0 Token） |
| **L3 图与网关集成** | 全部 **12 个黄金验收用例（`GC-01`–`GC-12`）**（含全路径轨迹与 7 日 `SUM(dau)` 数值真值）+ `META_QA` / `CHITCHAT` + `METRIC_CREATE` / `TABLE_CREATE` 审批闭环与 OLTP 建表拦截 + MySQL→CK 接入 + Spark/Flink/Hive `sql_only` + 分阶段审批 + 免 BI 内嵌图表 + FastAPI `/api/admin/traces` | `uv run pytest tests/integration -q`（0 Token） |
| **量化评测集（Eval）** | `Context Recall@K` (100%, 0 泄漏)、SQL/路由准确率 (100%)、护栏拦截率 (100%)、Skill 路由准确率 (100%) + Badcase 归因（[eval-report.md](docs/engineering/eval-report.md)） | `uv run python tests/evals/run_quant_eval.py`（0 Token） |
| **L4 真实模型评测** | 真实 **`gemini-3.5-flash-lite`**：中英文口语查数、明细含指标过滤、开放式多轮追问、安全与 SoD 审批 | `uv run python tests/evals/run_live_eval.py` |

---

## 版本路线图

- **`v0.1`（已完成）**：四包模块化单体、YAML 数据池 + SQLite 运行时持久化、LangGraph 编排、多方言 `sqlglot` 护栏、交互式 CLI 与 FastAPI 网关。
- **`v0.2`（推进中）**：已完成全路径轨迹监控、内存向量 + BM25 RRF 混合检索、MySQL→ClickHouse 接入、`sql_only`、分阶段域审批、`META_QA`/`CHITCHAT`、**声明式规则引擎三段式策略关卡（`governance_rules.yaml` + `PolicyEnginePort`）**、**直接资源操作（`METRIC_CREATE` / `TABLE_CREATE`）与 `AllowedStatement` 正向 AST 白名单及业务正则退场**；后续推进**领域知识库、一致性维度字典、AST 语义编译器**与 Web 会话页内联图表渲染（详见 [06-mvp-roadmap.md](docs/06-mvp-roadmap.md)）。
- **`v0.3` / `v1.0`（规划中）**：生产级外部数仓/调度/BI 适配器、异动并行诊断子图（`Subgraph + Send`）、`SqlAlchemyHubRepository`（Postgres）+ Web 管理后台。

## 项目结构

- `packages/oda-core/`：领域模型、SPI 契约、Fernet 加密与多方言 `sqlglot` AST 护栏
- `packages/oda-hub/`：元数据池、混合检索、RBAC/SoD 审批流与 FastAPI 网关
- `packages/oda-agent/`：LangGraph 编排内核、Prompt 模板、SQL 编译与 SQLite 运行时存储
- `packages/oda-adapters/`：可插拔外部适配器（数仓、目录、BI、接入、轨迹监控）
- `skills/` 与 `scripts/`：可复用数据领域技能（[sql-quality-review](skills/sql-quality-review/SKILL.md)、[metric-reconciliation](skills/metric-reconciliation/SKILL.md)）、交互式 CLI（`oda_cli.py`）与 stdio MCP 服务（`oda_mcp_server.py`）

## 相关文档与协议

- 系统架构与设计说明：[docs/README.md](docs/README.md)
- 黄金验收用例与量化评测：[docs/specs/mvp-v0.1-golden-cases.md](docs/specs/mvp-v0.1-golden-cases.md) ｜ [docs/engineering/eval-report.md](docs/engineering/eval-report.md)
- 工程变更日志：[docs/engineering/harness-changelog.md](docs/engineering/harness-changelog.md)
- 仓库开发规范（面向 AI 编程工具的约束说明）：[AGENTS_zh.md](AGENTS_zh.md) ｜ [AGENTS.md](AGENTS.md)
- 贡献指南、安全策略与开源协议：[CONTRIBUTING.md](CONTRIBUTING.md) ｜ [SECURITY.md](SECURITY.md) ｜ [Apache-2.0](LICENSE)
