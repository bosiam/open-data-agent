# 03. LangGraph 编排与 SQL 生成全链路

> 上一篇：[02. 统一后台数据池与上下文工程](02-control-hub-and-context.md) ｜ 下一篇：[04. 审批门禁、安全与记忆体系](04-governance-and-memory.md)

---

## 3.1 端到端主业务与三路径执行流程图（`StateGraph`）

控制面操作（上下文召回、草稿回流、分域审批单）通过 `HubClient` 走 `oda-hub`，执行面操作（查数、数据接入、批/流作业草稿、BI 预览）通过 **领域 Skills → SPI Adapters** 直连外部引擎。**`complexity_check` 先显式分流为 Path A / B / C 三条路径**，各阶段产物统一过 `guardrails` 硬门禁后再按条件边四路分流（`blocked` / `sql_only` / `execute` / `approval_gate`），图中显式标明 **LLM 推理**、**确定性代码（0 LLM）** 与 **人工介入（`interrupt`）**：

```mermaid
flowchart TD
    START(["START"]) --> intake["1. intake (Code 脱敏 + tier_fast 意图)"]
    intake -->|blocked| blocked_refusal["14. blocked_refusal (0 DB 硬拦截)"]
    intake -->|chitchat / anomaly| deliver_chitchat["2. deliver_chitchat (Lane 0)"]
    intake -->|continue| query_enhance["3. query_enhance (指代消解 + Gate 1 全局天花板)"]

    deliver_chitchat --> archive_memory["15. archive_memory (SQLite 落盘)"]

    query_enhance -->|Gate 1 blocked| blocked_refusal
    query_enhance -->|clarify| clarify["4. clarify (Human interrupt 追问)"]
    query_enhance -->|match| context_match["5. context_match (RRF 召回 + 黑名单剔除)"]
    clarify --> context_match

    context_match -->|blocked| blocked_refusal
    context_match -->|meta_qa| deliver_meta_qa["6. deliver_meta_qa (Lane 1 脱敏元数据问答)"]
    context_match -->|check| complexity_check["7. complexity_check (Gate 2 表级策略 + 路径规划)"]
    deliver_meta_qa --> archive_memory

    complexity_check -->|Gate 2 blocked| blocked_refusal
    complexity_check -->|draft| compile_or_draft["8. compile_or_draft (双轨编译 / tier_sql / CANNOT_ANSWER)"]
    compile_or_draft --> guardrails["9. guardrails (Gate 3 声明式 AST 策略引擎)"]

    guardrails -->|blocked| blocked_refusal
    guardrails -.->|FEEDBACK_RETRY <=1| compile_or_draft
    guardrails -->|sql_only / 方言不兼容| deliver_sql_only["10. deliver_sql_only (Lane 2 纯 SQL)"]
    guardrails -->|execute| execute_and_deliver["11. execute_and_deliver (沙箱执行 + 自愈复检 + ECharts)"]
    guardrails -->|Path B/C| release_gate["12. release_gate (域 Owner interrupt + SoD)"]

    release_gate -->|approve| atomic_commit["13. atomic_commit (原子落盘与晋升)"]
    release_gate -.->|reject / revise| compile_or_draft
    release_gate -->|cancel / 超限| archive_memory

    atomic_commit -.->|next_stage| compile_or_draft
    atomic_commit -->|execute| execute_and_deliver
    atomic_commit -->|archive| archive_memory

    deliver_sql_only --> archive_memory
    execute_and_deliver --> archive_memory
    blocked_refusal --> archive_memory
    archive_memory --> END(["END"])
```

### 3.1.0 三路径入口与分阶段域审批 Loop（Fail-Fast · SoD 职责分离）

在真实企业治理中，**指标、数仓建表/任务、公共 BI 看板分别归属不同专业团队**，发起需求的用户只能做意图澄清（`clarify`），**绝不充当资产合不合理的裁判**。因此 `Path B / C` 采用 **「分阶段推进 Loop」**：上游阶段经对应域 Owner 审批通过并落地后，才进入下一阶段；一旦上游被驳回，立刻局部重修或终止，**绝不浪费 Token 生成下游草稿，也绝不发无效审批单打扰下游团队**：

```mermaid
flowchart LR
    compile_or_draft["compile_or_draft (当前阶段草稿: metric / ddl_job / bi)"] --> guardrails["guardrails (Gate 3 AST 门禁)"]
    guardrails -.->|FEEDBACK_RETRY <=1| compile_or_draft
    guardrails -->|pass| release_gate["release_gate (域 Owner 审批 + SoD)"]
    release_gate -.->|Loop 2: reject 局部重修| compile_or_draft
    release_gate -->|cancel / 超上限| archive_memory["archive_memory"]
    release_gate -->|approve| atomic_commit["atomic_commit (当前阶段原子落盘)"]
    atomic_commit -.->|Loop 3: next_stage 推进下一域| compile_or_draft
    atomic_commit -->|终审完成且需出数| execute_and_deliver["execute_and_deliver"]
    atomic_commit -->|终审完成归档| archive_memory
```

> **核心工程约束**：
> 1. **`canonical_query` 单点真相**：`query_enhance` 必须将相对时间（“上个月”“近 7 天”）换算为绝对日期区间，并消解多轮指代（“那华北呢”），**严禁在此阶段猜测表名/字段名**；下游所有召回、编译与校验统一消费 `canonical_query`。
> 2. **生成与执行隔离 + 步进权归成功方**：任何 LLM 产出（SQL / Python）绝不直连执行节点，必须经 `sql_validate` 与 `guardrails`；只有真正执行成功才推进状态，失败时将数据库报错原文回喂生成节点修复。
> 3. **语义不断层**：语义模型不仅用于规划，还直接参与 `semantic_compile` 与 `draft_pipeline`（避免上游读了口径、SQL 生成却读不到的断边问题）。

### 3.1.1 执行图全节点说明书（4 大执行通道 · Node-by-Node 职责与 LLM 边界）

为防止主图随业务场景膨胀，所有请求按底层执行边界收束为 **4 条标准通道**：
- **Lane 0（`CHITCHAT` 纯对话与帮助）**：`intake → deliver_chitchat → archive_memory`（0 目录、0 数仓、0 审批）；
- **Lane 1（`META_QA` 只读元数据与知识问答）**：`intake → query_enhance → context_match → deliver_meta_qa → archive_memory`（仅查 `oda-hub` 脱敏目录/血缘/任务/数据源/未来知识库，0 SQL、0 数仓）；
- **Lane 2（Path A 只读数据消费与分析）**：查数仓 / 内联图表 / `sql_only` / 未来异动只读诊断（免审批）；
- **Lane 3（Path B / C 生产资产变更与发布）**：指标 / 建表 / 作业 / 公共 BI，强制走 `domain_approval_gate → atomic_commit`。

下表逐一说明 `StateGraph` 全部 15 个节点的执行类型、输入/输出状态、核心决策逻辑与失败/回退行为，明确区分 **确定性代码硬约束** 与 **LLM 推理边界**：

| 阶段 | 节点名 | 执行类型 | 实现状态 | 核心输入 → 输出状态 | 内部决策逻辑（硬规则 vs LLM 边界） | 失败 / 回退去向 |
|---|---|---|---|---|---|---|
| **Stage 1** | `1. intake` | **Code 护栏 + LLM (`tier_fast`) 意图** | ✅ 已实现（LLM-First `prompts/intent_classify.md` 输出 JSON `{intent, sql_only, inline_chart, chart_type}`，离线无模型回退规则） | `raw_query, user_role` → `intent, sql_only, inline_chart, matched_skills, allowed_tool_groups` | **纯 Code 硬执行**：明文密码拦截并脱敏覆写 `raw_query`、物理隐藏 Group E 生产发布工具、渐进匹配 `SKILL.md`；**意图分类**：优先由 `tier_fast` 输出结构化 JSON，不靠正则前置拦截 | 命中明文密码/越权 → `blocked_refusal`；`CHITCHAT` / `ANOMALY_DIAGNOSIS` → `deliver_chitchat` |
| **Lane 0** | `deliver_chitchat` | **LLM (`tier_fast`) + Code 兜底** | ✅ 已实现（`prompts/chitchat.md`，无模型时回退静态说明） | `raw_query, session_turn_summaries(20)` → `deliverable_status=chitchat / unsupported_roadmap, final_answer` | 注入当前会话历史回答问候、会话回顾、通用数据概念与礼貌拒答无关闲聊；`ANOMALY_DIAGNOSIS` 明确给出 v0.3 能力边界提示；0 目录/数仓调用 | 进入 `archive_memory` |
| **Stage 1** | `2. query_enhance` | **LLM (`tier_fast`) + Code 日期/全局策略** | ✅ 已实现（含新话题禁上下文污染、动态 `date.today()` 与 **Policy Gate 1 全局语义短路**） | `raw_query, session_turn_summaries(5)` → `canonical_query, requested_time_range_days` | **`tier_fast`（`prompts/query_enhance.md`）** 仅对多轮追问消解指代；**纯 Code** 动态换算日期并按 `governance_rules.yaml` 动态天花板做 Policy Gate 1 短路 | 超全局天花板 → `blocked_refusal`（0 召回/0 DB）；核心口径歧义 → `clarify` |
| **Stage 1** | `clarify` | **Human `interrupt`** | ✅ 已实现 | `canonical_query` → `clarified_details, canonical_query` | 仅在缺关键定义/窗口且无个人偏好默认值时向**提问人本人**同步追问（提问人只做意图澄清，不充当资产审批裁判） | 用户补充后自动恢复并进入 `context_match` |
| **Stage 1** | `3. context_match` | **纯 Code（0 LLM）** | ✅ 内存向量+BM25 RRF 混合检索、敏感列剔除、血缘/任务投影合一与黑名单过滤已实现<br>🚧 知识库/看板目录与外部 `pgvector` 适配器规划中 | `canonical_query, intent` → `recalled_metrics, recalled_tables, recalled_data_sources, lineage, jobs, domain` | 调用 `HubClient.recall_context`：按黑名单与 `sensitivity_overrides` 剔除禁用表、L3/L4 敏感列及血缘/任务中的黑名单 URN；`META_QA` 返回脱敏全目录；其余路径命中指标直拉绑定表，否则走 `HybridRrfRetriever` | 显式请求黑名单表 → `blocked_refusal`；`intent == META_QA` → `deliver_meta_qa` |
| **Lane 1** | `deliver_meta_qa` | **LLM (`tier_fast`) + Code 兜底** | ✅ 已实现（`prompts/meta_qa.md`，无模型时回退确定性列表）<br>🚧 看板与知识库文档盘点规划中 | `recalled_metrics, recalled_tables, recalled_data_sources, recalled_jobs, recalled_lineage` → `deliverable_status=meta_qa, final_answer` | 严格基于 `oda-hub` 脱敏目录回答是非存在性（如「有没有某表」）、字段定位、对比、血缘与清单盘点，严禁编造目录外资产；0 SQL、0 数仓执行 | 进入 `archive_memory` |
| **Stage 1** | `4. complexity_check` | **Code 硬路由 + 策略引擎** | ✅ 受限源保护（支持数据源级 `specific_wins` 豁免）、防重任务、可配置默认数据源、**Policy Gate 2 表级前置校验** 已实现 | `intent, recalled_metrics, recalled_tables, recalled_jobs, requested_time_range_days` → `sop_path, target_dialect, effective_policy, stage_queue` | **纯 Code 一票否决**：① 合并 `global → domain → role → datasource → table` 生成 `effective_policy`；② 校验 `forbid_oltp_direct_query` 与表级 `max_time_range_days`；③ 查 `recalled_jobs` 防重任务与跨引擎 Join 升 Path B | 策略违规 / 受限源 / 重复任务 → `blocked_refusal`；其余 → `compile_or_draft` |
| **Stage 2** | `5. compile_or_draft` | **LLM (`tier_sql`) + Code 双轨** | ✅ Path A 与 `sql_only` 已接入 `tier_sql` 与 `CANNOT_ANSWER:` 防静默造假；Path B/C 草稿当前走确定性模板<br>🚧 Path B/C 指标/DDL 独立 LLM 模板规划中 | `sop_path, current_stage, recalled_*` → `draft_metric_path / draft_ddl / draft_sql / bi_draft` | Path A 标准指标走 `compiler` 确定性编译；开放查数与 `sql_only` 任务走 **`tier_sql`**（`prompts/sql_generate.md` 注入目录/指标/血缘/任务/Skill）；缺失业务字段必须返回 `CANNOT_ANSWER:` 中止查数（不回退全表编译） | `CANNOT_ANSWER:` → `UNSATISFIABLE_SCHEMA` 阻断；异构接入遇未注册源库 → `interrupt(bind_datasource)` |
| **Stage 2** | `6. sql_validate & guardrails` | **纯 Code（0 LLM）** | ✅ **Policy Gate 3 声明式 AST 策略引擎**（`DefaultPolicyEngine` + `SqlglotValidator`）与方言兼容检查已实现<br>🚧 L2 Calcite Sidecar 规划中 | `draft_sql, draft_ddl, target_dialect, effective_policy` → `normalized_sql, policy_warnings` 或 `guardrail_retry_pending` / `blocked_reason` | 复用 `governance_rules.yaml`（含收编黑名单）做 `sqlglot` AST 终检：禁删、黑名单、禁 `SELECT *`、禁无 `ON` 笛卡尔积、最大关联表数、子查询深度、分区列过滤、LIMIT `AUTO_REWRITE` 补齐/裁剪；可修复违规触发 1 次 `FEEDBACK_RETRY` | 首次可修复违规 → `compile_or_draft` 重写 1 次；硬违规或重试仍违规 → `blocked_refusal`；方言不兼容 / `sql_only` → `deliver_sql_only` |
| **Stage 3** | `blocked_refusal` | **纯 Code（0 LLM）** | ✅ 已实现 | `blocked_reason` → `final_answer, status` | 返回结构化安全拒答说明，写入 `audit_logs`，保证 **0 次数据库触达** | 进入 `archive_memory` 落盘审计 |
| **Stage 3** | `deliver_sql_only` | **纯 Code（0 LLM）** | ✅ 已实现（含 Spark/Flink/Hive 任务 SQL） | `draft_ddl, draft_sql, target_dialect` → `deliverable_status=sql_only, final_answer` | 路由优先级高于 `release_gate`；跳过 `QueryPort`（0 次 DB 执行、0 审批挂起），交付已过目标方言 AST 校验的 SQL/DDL 供搬运至外部平台执行 | 进入 `archive_memory` |
| **Stage 3** | `execute_and_deliver` | **Code 沙箱 + LLM (`tier_reasoning`)** | ✅ 已实现 | `draft_sql, inline_chart` → `query_result, chart_spec, bi_draft, final_answer` | **纯 Code** 走只读沙箱执行（失败时 `tier_sql` 1 次自愈且必重过 L1 AST）、按需构造免 BI 内嵌 ECharts `chart_spec`；**`tier_reasoning`（`prompts/answer_synthesize.md`）** 只陈述已验证数据事实 | 进入 `archive_memory` |
| **Stage 3** | `domain_approval_gate` → `atomic_commit` | **Human `interrupt` → 纯 Code** | ✅ 已实现（`staged`/`bundled`、指标晋升落盘、驳回终止与上限） | `current_stage, bundle` → `committed_stages, next_stage` | 按阶段路由给对应域 Owner（`metric_owner` / `data_eng_owner` / `bi_owner`）异步审批并校验 SoD；通过后晋升新指标写入 `metrics.yaml` 并回写目录/血缘/`jobs` | 驳回 → **Loop 2** 局部重修并沉淀 Bad Case；`cancel` 或超最大驳回次数 → 终止至 `archive_memory`；还有下一阶段 → **Loop 3**；终审完成且需出数 → 衔接 `execute_and_deliver` |
| **Stage 4** | `archive_memory` | **Code 落盘 + 可选摘要** | ✅ SQLite 持久化已实现<br>🚧 Postgres 与 `tier_fast` 摘要规划中 | `final_answer, query_result` → SQLite / Postgres 持久化 | 后端统一落盘脱敏 `task_messages`、更新最近 5 轮 `session_turn_summaries`（当前模板拼接，生产可选 `tier_fast` 压缩）并上报 OTel Trace | `END` |

### 3.1.2 意图驱动的元数据按需召回矩阵（`context_match`）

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

| 路径 | 触发条件 | 过程特征 | 门禁与审批策略 |
|---|---|---|---|
| **路径 A · 轻量** | 指标已注册 **且** 同引擎现有表字段完备 | 语义编译与方言转译 → `guardrails` 校验 → `sql_only` 直出 SQL（0 次 DB 触达）或沙箱执行返回 **表格 / 对话内嵌图表（ECharts/Vega-Lite JSON，免外部 BI）** / 私有 BI 草稿 | **0 次（免审直出）** |
| **路径 B · 中量** | 指标已注册 **但** 缺加工表/需跨引擎同步/需建作业 | 阶段队列 `[② 建表/作业 → ③ 查询/BI]`：先过 **数仓/运维负责人审批** 并建表回填 → 再进入 ③（查数/内嵌图表免审直出，发布公共 BI 路由 BI 管理员） | **分阶段域审批（`staged` 默认）**；小团队可配 `bundled` 合并 1 次 |
| **路径 C · 重量** | 指标未注册（或口径冲突） | 阶段队列 `[① 新指标 → ② 建表/作业 → ③ 查询/BI]`：**① 先过指标治理负责人审批**（驳回即 Fail-Fast，绝不触发 ②③）→ 通过落地后再依次推进 ②、③ 并最终出数 | **分阶段域审批（`staged` 默认）**；小团队可配 `bundled` 合并 1 次 |

---

## 3.2 双轨 SQL 生成、多方言适配与多层校验闭环

本节是主图 **`STAGE 2（Path A/B/C 草稿节点）→ 6. sql_validate & guardrails（含 Loop 1）`** 的内部实现展开。

### 3.2.1 为什么要做“双轨”，而不是全让 LLM 直接写 SQL？

企业级 Data Agent 在 SQL 生成上存在一对天然矛盾：
- **纯 Text-to-SQL（全靠 LLM 裸写）的死穴**：**口径漂移与幻觉**。同一个“净 GMV”，LLM 今天记得剔除测试单、明天忘了剔除退款单，或者把 `paid_at` 错写成 `created_at`，导致业务与财务数据对不上；
- **纯语义层（只许选预定义指标）的死穴**：**覆盖不了开放探索与数仓研发**。一旦遇到临时明细查数、复杂窗口留存计算、或建表 DDL / ETL 加工，语义层就会彻底卡死。

因此平台采用 **双轨制**：**确定性标准指标走轨道 1（零口径幻觉），开放查数与建表/ETL 走轨道 2（保留灵活度）**，两条轨道最终**统一收口到同一套 L1/L2/L3 硬校验护栏**：

![双轨 SQL 生成与多层校验闭环](assets/dual-track-sql.svg)

### 3.2.2 两条轨道具体怎么做？（含执行示例）

| 维度 | 轨道 1 · 语义确定性编译（Semantic Compile） | 轨道 2 · 物理 SQL / DDL 生成（Physical Draft） |
|---|---|---|
| **对应主图节点** | `Path A` 标准指标查数、`Stage ③` 指标出数 / BI | `Path B / C`（`Stage ②` 建表·ETL）、`Path A` 开放式明细/归因查数 |
| **触发条件** | `3. context_match` 命中已注册标准指标，且绑定表字段完备 | 未命中标准指标，或需要生成建表 DDL / 同步配置 / 复杂加工 SQL |
| **LLM 负责什么** | **不写 SQL**，只输出极简 JSON `SemanticQueryAST`（如 `{metric: "net_gmv", dims: ["region"], date: ["2026-03-01", "2026-03-31"]}`） | 结合 `target_dialect` + 方言提示（Dialect Hints）+ 裁剪 Schema，直接生成目标方言 DDL / SQL |
| **代码负责什么** | 1. `SemanticPort` 从 `oda-hub` 取出官方口径公式、必带过滤条件（如 `is_test=0 AND status='PAID'`）和标准 Join，**确定性拼出标准 SQL**；<br>2. `sqlglot` 读取目标表的 `engine_dialect`（如 `clickhouse` / `hive`），自动转译日期函数（`DATE_SUB` ↔ `toDate`）、引号和分页语法 | 1. 仅注入当前引擎的简短 Dialect Hints（如 ClickHouse 的 `FINAL/argMax`、Hive 的 `dt` 分区剪枝），防模型写错方言；<br>2. 跨库数据接入（如 MySQL → ClickHouse）**严禁写 Python 拉大表**，改由 `ingestion_skill` 做确定性类型映射（如 `DATETIME/DECIMAL → MergeTree`）并自动剔除 L3/L4 敏感列 |
| **核心收益** | **口径 100% 确定、零幻觉**；底表从 MySQL 迁移到 ClickHouse 时口径无需重写 | 覆盖明细探查、复杂 ETL、异构建表等语义层无法表达的场景 |

### 3.2.3 统一收口：L1 / L2 / L3 多层校验与 Loop 1 报错自愈

无论轨道 1 还是轨道 2 产出的 SQL / DDL，**严禁直连数据库执行**，必须按顺序经过主图 **`6. sql_validate & guardrails`**：

1. **L1 · `SqlglotValidator`（必选，纯 Python 毫秒级）**：按目标表 `engine_dialect` 解析真实 AST——硬拦截 `DROP / DELETE / TRUNCATE` 与未授权写操作、抽取全部表名/列名核对黑名单与 L3/L4 敏感策略、自动注入安全 `LIMIT`。
2. **L2 · `CalciteSidecarValidator`（可选，企业强类型模式）**：**不将 Apache Calcite JVM 硬嵌入 Python 核心进程**（保持开源内核轻量可单机秒启）；默认 L1 + L3 已覆盖绝大多数场景，仅在企业需要跨异构引擎严格类型推导、Flink UDF 签名校验或 `RelNode` 优化时，按需外挂独立 JVM Sidecar。
3. **L3 · 目标引擎 `EXPLAIN` 预检（`QueryPort / BatchComputePort.explain`）**：真正执行前先让目标数仓跑一次执行计划，验证真实权限、表分区与扫描行数预估，防止全表扫描打垮线上集群。
4. **Loop 1 · 报错回喂自愈**：上述任一层校验失败时，将**结构化错误位置与引擎报错原文**回喂生成节点自动修正（MVP 最多 1 次，生产最多 3 次），超限则终止并向用户返回清晰原因。

---

## 3.3 异动分析并行诊断子图（`Subgraph + Send`，v0.3 启用）

面对“今天 DAU 怎么突然跌了 20%？”等探索型问题，主图 `4. complexity_check` 走右上角只读旁路（免审批），通过 LangGraph `Send` 并行扇出 3 个只读 Worker：**① 查询昨夜调度/作业是否失败或延迟**、**② 查 `oda-hub` 血缘核查上游表分区完整性**、**③ 沙箱按渠道/端/地域下钻对比 SQL**，最后由 Reducer 交叉验证证据，区分 **“管道故障”** 与 **“真实业务波动”** 并输出根因报告。

---

## 3.4 前后端流式事件契约（SSE / WebSocket）

通过 LangGraph `astream(..., stream_mode=["updates", "messages", "custom"])` 统一推送标准事件：
- `node_started / node_completed`：展示路径阶段进度；
- `token_delta`：流式输出口径解读与诊断文本；
- `artifact_preview`：推送语义 AST、SQL 草案、采样前 20 行或私有 BI 预览链接；
- `interrupt_required`：弹出同步追问表单或异步 `Release Bundle` 审批卡；
- `error_notice`：透出安全拦截或降级提示。
