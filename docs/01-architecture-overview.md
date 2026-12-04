# 01. 架构总览与核心设计哲学

> 返回目录：[docs/README.md](README.md) ｜ 下一篇：[02. 统一后台数据池与上下文工程](02-control-hub-and-context.md)

---

## 1.1 入口与出口双收敛

大数据平台的自然语言诉求看似发散，但在工程执行面**入口与出口高度收敛**：
- **入口收敛**：仅承接标准化数据交付（即席查询、BI 看板、指标 API、用户标签、特征宽表、**数据接入/同步**、ETL 管道）及 1 类只读诊断（异动根因/质量排查）。
- **出口收敛**：内核资产统一沉淀为 **“业务口径 + 数据逻辑（`DataLogicAsset`）”**，BI 看板、数据 API、标签与特征组只是它的多通道发布载体；下游出口下线时，内核口径与逻辑完整保留。

## 1.2 骨架提前定义，血肉动态生成

| 维度 | 提前定义清楚（LangGraph 骨架 / 代码硬约束） | 交给 Agent 动态决定（LLM 节点内推理） |
|---|---|---|
| **流程路由** | 7 类任务分类、A/B/C 三路径及并行诊断子图拓扑 | 歧义归类、是否触发追问、默认业务假设推断 |
| **SQL 与逻辑** | 语义 AST 契约、多方言转译、SQL 只读/禁删 AST 校验、引擎预检 | 选用哪些指标/维度、复杂 ETL 的 SQL 逻辑与图表选型 |
| **安全与门禁** | 双角色 Tool RBAC、黑名单、可配置 SoD 职责分离、禁止物理删除 | 生成审批摘要、驳回后的自动修正方案 |
| **容错边界** | 重试上限、沙箱超时、成本熔断阈值 | 报错归因后的语句改写与探查顺序调整 |

> **核心信条**：Prompt 会遗忘，**LangGraph 图拓扑、AST 改写器与后台门禁不会遗忘**。

---

## 1.3 总体架构：双平面解耦（控制面 + 执行面）与模块化单体

系统针对**垂直数据团队（单组织、多会话）**场景设计，采用 **控制面/执行面双平面解耦** + **Modular Monolith（模块化单体）** 架构：

- **控制与上下文面（`oda-hub`）**：统一汇聚表目录、血缘、指标口径、个人/组织记忆、会话、LLM 配置、黑名单与 `Release Bundle` 审批单；
- **数据与执行面（Skills → SPI Adapters）**：Agent 通过标准化的 **领域 Skill**（如 `query_skill`、`ingestion_skill`、`batch_job_skill`、`stream_job_skill`、`bi_skill`）调用底层可插拔 **SPI Adapter**，直接与数仓查询引擎、异构数据同步引擎、离线批处理/调度系统、实时流计算引擎和 BI 看板交互，并将执行结果、新资产草稿与血缘回流上报至 `oda-hub`。

```mermaid
flowchart TB
    PORTAL["接入层: User Portal / Release Workbench / Admin Console / OpenAPI / 可选 MCP"]
    AGENT["oda-agent 包 (LangGraph 编排内核): StateGraph(A/B/C) / Subgraphs / interrupt+Command"]

    subgraph CTRL["控制与上下文面 (Control & Context Plane)"]
        CLIENT["HubClient 边界: InProcessHubClient(MVP) | HttpHubClient(拆分部署)"]
        HUB["oda-hub 包 (统一后台数据池): 数据源与目录双表 / 血缘 / 指标 / 记忆 / 会话与LLM / 黑名单与审批"]
        INGEST["三路汇聚: 1.后台人工CRUD与Excel上传 | 2.外部OpenAPI上报 | 3.Agent执行回流"]
    end

    subgraph EXEC["数据与执行面 (Data & Execution Plane)"]
        SKILLS["执行 Skills: query_skill / ingestion_skill / batch_job_skill / stream_job_skill / bi_skill"]
        SPI["SPI 适配器层 (oda-adapters): QueryPort&SandboxPort | IngestionPort | BatchComputePort&SchedulerPort | StreamComputePort | BIPort"]
        EXT["外部数据系统: 业务库&数仓 / 数据同步引擎 / 离线批处理与调度 / 实时流计算 / BI看板"]
    end

    PORTAL --> AGENT
    PORTAL --> HUB
    AGENT -- "上下文召回 / 草稿与血缘回流 / 审批挂起" --> CLIENT
    CLIENT --> HUB
    INGEST --> HUB
    AGENT -- "直接调用执行 Skill" --> SKILLS
    SKILLS --> SPI
    SPI --> EXT
    SKILLS -. "执行结果与血缘回流" .-> CLIENT
```

### 为什么采用 Modular Monolith + 双实现 `HubClient`？

1. **代码物理分离，随时可拆**：`oda-agent` 与 `oda-hub` 作为两个独立 Python 包存在，**强制禁止 `oda-agent` 直接 `import` `oda-hub` 的 ORM 模型或数据库会话**，确保控制面交互严格走契约接口。
2. **MVP 单进程轻装上阵**：MVP 阶段注入 `InProcessHubClient`（同进程直调 Service，零网络延迟、堆栈清晰易调试）；后期需要独立扩缩 Agent Worker 与后台服务时，仅通过环境变量 `ODA_HUB_CLIENT_MODE=http` 切换为 `HttpHubClient`，业务代码零改动。
3. **对外协议统一**：`oda-hub` 同一套 Service 层同时暴露为 **FastAPI REST OpenAPI**（给前端与外部上报）及可选 **MCP Endpoint**（给外部 Agent 生态），共享同一份鉴权与黑名单校验。

---

## 1.4 业务分组标签（`domain`）与单组织多会话边界

Data Agent 本身属于**垂直数据工具**（服务单一企业的数据团队与业务方），因此架构上**主动去冗余**：
- **不做多租户（`tenant_id`）软隔离**：不引入租户配额计费、跨租户硬隔离与全表 `tenant_id` 注入，大幅降低表结构、SQL 改写与检索复杂度；保留完整的**多会话（`session_id` / `thread_id`）并发与持久化**支持。
- **`domain` 定位为可选业务分组标签（默认 `"default"`）**：例如 `trade`、`user`、`product`、`traffic`、`supply_chain`，仅用于**资产分类展示、上下文召回软优先过滤、以及可选的审批路由归属**，不作为强权限隔离墙；单团队或小规模场景可直接全部归入 `"default"`。

---

## 1.5 LangGraph 与 LangChain 分工及依赖边界

> **依赖克制原则**：**只引入 `langgraph` + `langchain-core`（及轻量 OpenAI 兼容协议包 `langchain-openai`），严禁引入重型 `langchain` 全家桶（`langchain-community` / `AgentExecutor` / Legacy Chains）**。

| 组件包 | 采用的能力 | 明确不用的部分 |
|---|---|---|
| **`langgraph`**（编排骨架） | `StateGraph` + Conditional Edges（A/B/C 三路径）、`Subgraph` + `Send`（并行诊断）、`interrupt()` + `Command(resume=...)`（追问与发布门禁）、`BaseCheckpointSaver`（绑定 `thread_id` 持久化图状态）、`BaseStore`（个人/组织记忆存储） | — |
| **`langchain-core`**（模型与工具抽象层） | `BaseChatModel` 统一模型接口、`with_structured_output(Pydantic)` 结构化输出、`@tool` 工具定义、`AnyMessage` 消息契约、`CallbackHandler`（对接 OTel Tracing） | Legacy `Chain` / `LLMChain` / 复杂 `LCEL` 嵌套 |
| **`langchain-openai`**（协议驱动） | 对接 OpenAI、DashScope、DeepSeek、vLLM、Ollama、SGLang 等所有 OpenAI 兼容协议模型 | — |
| **`langchain-mcp-adapters`**（M2 可选） | 仅在需要双向接入外部 MCP Tool Server 时按需引入 | — |
| **明确排除** | — | `langchain` 主包、`langchain-community`、`AgentExecutor`（黑盒 ReAct 循环与平台确定性门禁冲突） |
