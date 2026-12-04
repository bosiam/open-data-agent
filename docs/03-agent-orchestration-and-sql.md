# 03. LangGraph 编排与 SQL 生成全链路

> 上一篇：[02. 统一后台数据池与上下文工程](02-control-hub-and-context.md) ｜ 下一篇：[04. 审批门禁、安全与记忆体系](04-governance-and-memory.md)

---

## 3.1 端到端主业务与三路径执行流程图（`StateGraph`）

控制面操作（上下文召回、草稿回流、审批单）通过 `HubClient` 走 `oda-hub`，执行面操作（查数、批/流作业草稿、BI 预览）通过 **领域 Skills → SPI Adapters** 直连外部引擎，按语义与表就绪度自动分流：

```mermaid
flowchart TD
    START(["用户输入自然语言需求"]) --> INTAKE["intake: 意图分类 + 注入双角色RBAC与Skill摘要"]
    INTAKE --> QE["query_enhance: 结合当前时间与多轮滑动摘要生成 canonical_query (绝对日期/指代消解, 严禁猜表)"]
    QE --> CLARIFY{"是否严重歧义且无默认假设?"}
    CLARIFY -- "是" --> INT_CLARIFY["interrupt: 同步追问澄清"]
    INT_CLARIFY --> MATCH
    CLARIFY -- "否" --> MATCH["context_match: 按意图路由调Hub Context Recall (指标阈值检测 + 表召回 + 列精确捞取 + 按需血缘/任务/看板)"]

    MATCH --> ROUTE{"complexity_check: 路径自动判定 (含跨引擎检测)"}

    ROUTE -- "诊断类: 异动/质量排查" --> DIAG["进入只读并行诊断子图 (见 §3.3)"]
    DIAG --> END_NODE(["返回结论"])

    ROUTE -- "路径 A: 同引擎现表足且指标已注册" --> PA_COMPILE["semantic_compile: 语义层编译 + 目标方言转译"]
    PA_COMPILE --> PA_SANDBOX["sandbox_exec: SqlEngine校验 + query_skill 沙箱只读执行"]
    PA_SANDBOX --> PA_BI["bi_create_draft: bi_skill 生成私有预览 / 返回结果"]
    PA_BI --> DELIVER

    ROUTE -- "路径 B: 指标已有, 缺加工表/跨引擎/需建作业" --> PB_DRAFT["draft_pipeline: 按需懒加载血缘与已有任务, 生成方言DDL/批流作业草稿 + BI/API草稿"]
    ROUTE -- "路径 C: 指标缺失, 全链路新建" --> PC_METRIC["draft_metric_spec: 生成指标口径草案并回写Hub"]
    PC_METRIC --> PB_DRAFT

    PB_DRAFT --> SQL_VAL["sql_validate: L1 方言AST + 可选L2 Calcite + L3 引擎Explain"]
    SQL_VAL -- "报错且重试未超限" --> PB_DRAFT
    SQL_VAL -- "校验通过" --> GUARD["guardrails: 黑名单 / L3-L4敏感 / 成本 / 量级自动门禁"]

    GUARD -- "命中红线阻断" --> BLOCKED["安全拦截或降级LIMIT试跑"]
    GUARD -- "通过" --> GATE["release_gate: 生成 Release Bundle 并 interrupt 等待单次审批"]

    GATE -- "审批通过 Command(resume)" --> COMMIT["atomic_commit: Hub生效指标 + Skills发布作业/BI + 上报血缘"]
    GATE -- "审批驳回 Command(resume)" --> REVISE{"可自动修正?"}
    REVISE -- "是" --> PB_DRAFT
    REVISE -- "否" --> ARCHIVE

    COMMIT --> DELIVER["deliver: 记录Deliverable并上报血缘"]
    DELIVER --> ARCHIVE["archive_memory: 回流精炼多轮摘要与Bad Case至Hub"]
    ARCHIVE --> END_NODE
```

> **核心工程约束**：
> 1. **`canonical_query` 单点真相**：`query_enhance` 必须将相对时间（“上个月”“近 7 天”）换算为绝对日期区间，并消解多轮指代（“那华北呢”），**严禁在此阶段猜测表名/字段名**；下游所有召回、编译与校验统一消费 `canonical_query`。
> 2. **生成与执行隔离 + 步进权归成功方**：任何 LLM 产出（SQL / Python）绝不直连执行节点，必须经 `sql_validate` 与 `guardrails`；只有真正执行成功才推进状态，失败时将数据库报错原文回喂生成节点修复。
> 3. **语义不断层**：语义模型不仅用于规划，还直接参与 `semantic_compile` 与 `draft_pipeline`（避免上游读了口径、SQL 生成却读不到的断边问题）。

### 3.1.1 意图驱动的元数据按需召回矩阵（`context_match`）

为兼顾**口径准确性**（明细查询里也常包含“有效订单”“退款率”等指标过滤条件）与**低上下文噪声**（普通查数不需要加载血缘、任务与看板），阶段 2 将召回分为 **「轻量并行检测 + 阈值注入」** 与 **「重型工程元数据意图强门控」** 两层：

| 阶段 1 识别的意图 | 指标/口径池 (Metrics) | 表目录 + 方言 + 样例 (Catalog) | 已有看板 (BI) | 血缘 & 已有任务 (Lineage / Jobs) | 个人偏好 (Memory) |
|---|---|---|---|---|---|
| **纯闲聊 / 概念问答** | ❌ | ❌ | ❌ | ❌ | 可选 |
| **数据查询（明细 / 聚合统一）** | ✅ 并行轻量检索 + **高阈值过滤**（未命中则 0 Token 注入） | ✅ 命中指标则直拉绑定表；未命中则搜表 | ❌ | ❌（升级 Path B/C 时再懒加载） | ✅ |
| **BI 看板 / 图表** | ✅ | ✅ | ✅ 防重复建看板 | ❌（按需懒加载） | ✅ |
| **离线/实时任务开发 (ETL / Stream)** | ✅ 并行检测 + 阈值注入 | ✅ 源表 + 目标层表 | ❌ | ✅ 查上下游依赖与已有相似任务 | ✅ |
| **数据接入（异构库同步，如 MySQL → CK/Hive）** | ❌（按需检查敏感列策略） | ✅ 源库表 Schema + 目标库方言/规范 | ❌ | ✅ 查是否已有重复接入任务与血缘 | ✅ |
| **异常排查 / 波动归因** | ✅ | ✅ | ✅ 可选（定位受损看板） | ✅ 查上游任务故障与表就绪度 | ✅ |
| **元数据问答**（如“某表下游有哪些任务”） | 按问句指向 | 按问句指向 | 按问句指向 | ✅ | ❌ |

| 路径 | 触发条件 | 过程特征 | 门禁次数 |
|---|---|---|---|
| **路径 A · 轻量** | 指标已注册 **且** 同引擎现有表字段完备 | 语义编译与方言转译 → 沙箱执行 → 返回结果或私有预览 | **0 次（免审直出）** |
| **路径 B · 中量** | 指标已注册 **但** 缺加工表/需跨引擎同步/需建作业 | 懒加载血缘与已有任务 → 自动备齐 DDL、作业与 BI/API 草稿 | **1 次（Release Bundle）** |
| **路径 C · 重量** | 指标未注册（或口径冲突） | 先生成口径草案，再备齐下游草稿，合并送审 | **1 次（Release Bundle）** |

---

## 3.2 双轨 SQL 生成、多方言适配与多层校验闭环

平台严格区分 **“语义查询编译”** 与 **“物理作业/探索 SQL 生成”**，并在全链路原生支持多数据仓库方言（MySQL / ClickHouse / Trino(Presto) / Spark / Hive / StarRocks / Flink SQL）：

```mermaid
flowchart LR
    INTENT["用户意图"] --> MODE{"需求形态"}
    MODE -- "标准指标查询 (路径 A / BI / API)" --> AST["LLM 仅输出 SemanticQueryAST (指标+维度+过滤+粒度)"]
    AST --> SEM["SemanticPort 编译标准 AST → SqlEnginePort.transpile(write=target_dialect)"]
    MODE -- "复杂加工 / ETL / 多维归因 (路径 B/C/诊断)" --> LLM_SQL["tier_reasoning 注入 target_dialect + Dialect Hints + 裁剪Schema 生成目标方言 SQL"]

    SEM --> L1["L1 校验 (SqlglotValidator · 按 target_dialect 解析): 语法 / 禁止写删改 / 黑名单表列抽取 / 注入LIMIT"]
    LLM_SQL --> L1
    L1 --> L2{"是否启用 L2 静态强校验?"}
    L2 -- "企业模式 (CalciteSidecar)" --> CALC["CalciteSidecarValidator: 结合目录元数据做类型推导与RelNode检查"]
    L2 -- "轻量模式 (默认)" --> L3
    CALC --> L3["L3 预检 (QueryPort / ComputePort.explain): 目标引擎真实执行计划与扫描行数预估"]
    L3 -- "报错且未超重试上限" --> FIX["结构化错误回喂 LLM 自动修正"] --> L1
    L3 -- "通过" --> EXEC["进入沙箱执行或 Release Bundle 草稿"]
```

### 3.2.1 多存储引擎与方言处理规则
1. **表级绑定 `engine_dialect`**：每张物理表在 `catalog_physical_mirrors` 中明确标注方言（如 `mysql`、`clickhouse`、`trino`、`spark`、`hive`、`starrocks`、`flink`）。
2. **路径 A（语义编译）**：`SemanticPort` 先产出方言无关的标准查询 AST，再由 `SqlEnginePort.transpile(write=target_dialect)` 通过 `sqlglot` 确定性转译为目标方言（自动处理日期函数 `DATE_SUB / toDate / date_add`、反引号/双引号、分页与字符串拼接差异）。
3. **路径 B/C（LLM 物理 SQL 生成）**：Prompt 显式注入 `target_dialect` 及该引擎的简短 **Dialect Hints**（如 ClickHouse 的 `FINAL` / `argMax`、Presto/Trino 的 `APPROX_DISTINCT`、Spark/Hive 的分区剪枝写法），生成后由 `SqlglotValidator(dialect=target_dialect)` 校验并交目标引擎 `EXPLAIN`。
4. **跨存储引擎 Join 与异构数据接入（EL）**：
   - 若召回的候选表分属不同引擎（如 MySQL 维表 + ClickHouse 明细表），`complexity_check` **禁止走路径 A 直接单库查询**，自动路由至 **路径 B/C**——优先选择已配置的联邦查询引擎（如 Trino），或通过 **`ingestion_skill` → `IngestionPort`** 生成跨库数据接入草案；
   - **异构数据接入规范（如业务 MySQL → ClickHouse / Hive）**：严禁让 Agent 写 Python 脚本拉取大表搬运，而是由 `ingestion_skill` 自动完成 **目标表 DDL 跨方言类型映射**（如 MySQL `DATETIME/DECIMAL` → ClickHouse `MergeTree + ORDER BY` 或 Hive `ORC + dt 分区`）+ **同步任务配置草案**（全量/增量字段或 CDC、并发限流、L3/L4 敏感列自动剔除/脱敏）+ **调度草稿**，经 `Release Bundle` 审批后原子下发至专业同步引擎（SeaTunnel / DataX / Flink CDC 等）并回写源表到目标表的血缘。

- **关于是否使用 Apache Calcite 的架构决策**：
  - **不将 JVM 硬嵌入 Python 核心进程**，保持开源内核轻量可单机秒启；
  - 通过 **`SqlEnginePort`** 统一抽象：默认开箱使用纯 Python 毫秒级 **`SqlglotValidator`**（负责多方言 AST 解析/转译、只读/禁止删除安全拦截、黑名单校验与 `LIMIT` 改写）+ 目标引擎 `EXPLAIN` 预检；
  - 当企业场景需要跨异构引擎严格类型推导、Flink UDF 签名校验、列级血缘解析或 `RelNode` 优化时，按需挂载独立 **`CalciteSidecarValidator`（可选 JVM Sidecar）**。

---

## 3.3 异动分析并行诊断子图（`Subgraph + Send`，v0.3 启用）

面对“今天 DAU 怎么突然跌了 20%？”等探索型问题，主图不走发布审批，而是路由至只读并行诊断子图：

```mermaid
flowchart TD
    D_IN["诊断入口: 提取异常指标与时间窗口"] --> FANOUT["LangGraph Send 并行扇出"]
    FANOUT --> W1["Worker 1: 查询昨夜调度与计算任务是否失败/延迟"]
    FANOUT --> W2["Worker 2: 查询Hub血缘池核查上游表分区完整性"]
    FANOUT --> W3["Worker 3: 沙箱执行按渠道/端/地域下钻对比SQL"]
    W1 --> REDUCE["Reducer 节点: 交叉验证证据, 区分管道故障 vs 真实业务波动"]
    W2 --> REDUCE
    W3 --> REDUCE
    REDUCE --> D_OUT(["输出根因诊断报告与修复建议"])
```

---

## 3.4 前后端流式事件契约（SSE / WebSocket）

通过 LangGraph `astream(..., stream_mode=["updates", "messages", "custom"])` 统一推送标准事件：
- `node_started / node_completed`：展示路径阶段进度；
- `token_delta`：流式输出口径解读与诊断文本；
- `artifact_preview`：推送语义 AST、SQL 草案、采样前 20 行或私有 BI 预览链接；
- `interrupt_required`：弹出同步追问表单或异步 `Release Bundle` 审批卡；
- `error_notice`：透出安全拦截或降级提示。
