# 04. 审批门禁、安全治理与记忆体系

> 上一篇：[03. LangGraph 编排与 SQL 全链路](03-agent-orchestration-and-sql.md) ｜ 下一篇：[05. SPI 接口、数据模型与部署规范](05-spi-data-model-and-deploy.md)

---

## 4.1 SOP 全链路审批与门禁统一分类总览

全链路所有拦截、追问与审批动作统一归口为三大类：

| 分类 | 触发环节 | 具体拦截 / 审批项 | 裁决方 / 审批人 | 处理方式 |
|---|---|---|---|---|
| **一、系统自动门禁**<br>（Auto Guardrails） | `query_enhance` → `complexity_check` → `guardrails`（三段式策略关卡，共用 `governance_rules.yaml`） | 1. **Policy Gate 1 全局语义短路**：超动态全局天花板时间跨度直接阻断（0 召回/0 DB）；<br>2. **Policy Gate 2 表/源级前置校验**：按 `global → domain → role → datasource → table` 合并生效策略（配额与只读从库豁免走 `specific_wins`，黑名单表/L4 敏感列走 `tighten_only`），并将生效配额注入 `sql_generate*.md`；<br>3. **Policy Gate 3 后置 AST 终检**：`DefaultPolicyEngine` + `SqlglotValidator` 校验禁删、黑名单、禁 `SELECT *`、禁无 `ON` 笛卡尔积、最大关联表数、子查询深度、必填分区列及 LIMIT 上限（含自愈复检）。 | **声明式规则引擎自动裁决**<br>（`PolicyEnginePort`，零人工打扰） | 按动作级别执行：`AUTO_REWRITE`（自动补齐/裁剪 LIMIT 并附 `WARN`）、`FEEDBACK_RETRY`（回流 `compile_or_draft` 自动重写 1 次，再违规升级 `BLOCK`）、`BLOCK`（硬拦截写审计） |
| **二、同步对话介入**<br>（Sync `interrupt`） | `clarify` / `context_match` | 1. **严重歧义澄清**：核心指标/时间缺失且无个人偏好默认值；<br>2. **口径冲突确认**：个人非标习惯偏离组织标准口径。 | **需求提问人本人** | 对话态同步 `interrupt()` 追问，用户补充后立即继续 |
| **三、异步发布门禁**<br>（Domain Approval Gate / `Release Bundle`） | `domain_approval_gate`（仅路径 B/C 及公共 BI 发布；路径 A 查数/内嵌图表免审） | 支持 **`staged`（企业分域默认）** 与 **`bundled`（小团队可选）** 两种模式：<br>• **Stage ① 指标域**：新指标口径注册（路径 C）；<br>• **Stage ② 数仓/任务域**：物理建表 DDL、异构数据接入（`IngestionPort`）与批/流/调度作业上线；<br>• **Stage ③ 发布出口域**：公开 BI 看板分享、对外指标 API、标签/特征组生产上线。 | **对应域 Owner / 审批人**（`metric_owner` / `data_eng_owner` / `bi_owner`，经 `ApprovalPort` 路由；**绝不由提问用户充当裁判**） | 异步 `interrupt()` 挂起释放 Worker；上游驳回立即 Fail-Fast 局部重修或终止，不触发下游；通过后落地当前阶段并推进下一阶段 |

### 4.1.1 声明式规则引擎实现原理与三段式策略关卡（Policy Gates）

> 完整 Schema、SPI 契约与 `RC-01`–`RC-10` 验收基线见 [specs/v0.2-governance-policy-engine.md](specs/v0.2-governance-policy-engine.md)，核心实现位于 `packages/oda-core/src/oda_core/policy.py`。

系统所有查询治理配额与黑名单统一声明在单点配置文件 `data_pool/governance_rules.yaml` 中，由 `PolicyEnginePort`（默认实现 `DefaultPolicyEngine`）按 **`global (0) < domain (1) < role (2) < datasource (3) < table (4)`** 的作用域优先级确定性合并为强类型 `EffectivePolicy`：
- **配额与查询风格（`specific_wins`，局部优先）**：支持大明细表收紧（如 `trade.dwd_trade_orders_d` 限 90 天 + 必填 `dt`）、轻量汇总表放宽（如 `traffic.ads_traffic_dau_d` 放宽至 730 天），以及针对特定 OLTP 只读从库显式解除 `forbid_oltp_direct_query` 并叠加极严配额（1 天 / 50 行 / 禁 JOIN）。
- **硬安全底线（`tighten_only`，只紧不松）**：`blocked_table_patterns`（如 `ods_raw.*`）与 `blocked_column_patterns`（如 `*.phone`, `*.id_card`）在合并时恒取并集，任何局部配置均不可放宽全局底线；`HubRepository.list_blacklists()` 直接从中派生，消除多份安全配置分裂。

为在「最早时机拦截无效请求（Fail-Fast）」与「最晚时机确定性兜底（零漏检）」之间取得平衡，同一份 `governance_rules.yaml` 驱动主链路上的 **3 道策略关卡（`PolicyStage`）**：

| 策略关卡 | 挂载节点 | 此时已具备的上下文 | 校验与处理逻辑 | 收益与裁决动作 |
|---|---|---|---|---|
| **Policy Gate 1**<br>`PRE_SEMANTIC`（全局语义短路） | `query_enhance` 之后、`context_match` 之前 | 经 LLM 归一后的 `canonical_query`、`requested_time_range_days`、用户角色 `user_role` | 静态扫描已启用规则计算动态天花板 `ceiling = max(全局上限, 所有局部规则最大上限)`；若请求跨度 `> ceiling`（例如全局 365 天、特例表 730 天，用户查「最近 5 年」），直接拦截 | **0 召回、0 SQL 生成、0 DB 触达**，直接 `BLOCK` 路由至 `blocked_refusal`；同时不误杀合法特例表（如 2 年 DAU） |
| **Policy Gate 2**<br>`PRE_TABLE`（表/源级前置校验） | `complexity_check`（`context_match` 召回目标表与数据源之后） | 命中的 `recalled_tables`、`domain`、`datasource_id`、`requested_time_range_days` | 合并该表/源生效的 `EffectivePolicy`：① 校验 `forbid_oltp_direct_query`（默认拦未豁免的 OLTP 主库）；② 校验表级 `max_time_range_days`（如订单明细表查半年 > 90 天）；③ 通过后把生效配额格式化注入 `sql_generate*.md` | 在调用 `tier_sql` 之前阻断表级违规（`BLOCK`）；通过则事前告知 LLM 配额，大幅降低后续重试率 |
| **Policy Gate 3**<br>`POST_AST`（后置 AST 确定性终检） | `guardrails`（以及 `execute_and_deliver` SQL 报错自愈复检） | 真实生成的 `draft_sql` / `draft_ddl`、目标方言、SQL 实际引用的表集合 | 按 SQL 实际引用表加载 `EffectivePolicy`，经 `SqlglotValidator` + `sqlglot` AST 校验禁删、黑名单、禁 `SELECT *`（豁免 `COUNT(*)`）、禁无 `ON` 笛卡尔积、最大关联表数（排除 CTE）、子查询嵌套深度、必填分区列与 LIMIT 上限 | `AUTO_REWRITE`（自动补齐/裁剪 LIMIT 并附 `WARN`）、`FEEDBACK_RETRY`（带违规原因回流 `compile_or_draft` 自动重写 **1 次**，再违规则升级 `BLOCK`）、`BLOCK`（硬拦截写审计）；自愈路径同样受检防旁路 |

#### 架构选型说明（为何不采用通用表达式求值）
1. **三层正交分工**：开放自然语言中的模糊时间交由 `query_enhance` LLM 归一为绝对日期，再由代码算天数硬对比；SQL 生成期通过 Prompt 注入配额做事前引导（减少返工）；最终安全裁决与 LIMIT 改写完全交给 `sqlglot` AST（< 1ms、0 Token、100% 确定性，杜绝 LLM 解析 SQL 的概率漏检）。
2. **可推理与可合并**：结构化字段支持静态反推 Policy Gate 1 动态天花板、支持确定性 `specific_wins`/`tighten_only` 合并，并可直接拼装成 LLM 可读的 Prompt 配额约束；而黑盒表达式字符串无法反推天花板或自动转译给 LLM。
3. **平滑演进预留**：未来若需支持跨部门/时段/扫描行数的多维动态组合规则，只需将 `sqlglot` 抽取的标准化事实（`QueryFacts`）与 `UserContext` 喂给基于 `PolicyEnginePort` SPI 扩展的 `CEL`（Google Common Expression Language）或 `OPA/Rego` 适配器，上游 `graph.py` 零改动。

---

## 4.2 分阶段异步审批挂起与恢复时序图（支持 `staged` / `bundled` 策略与 SoD）

```mermaid
sequenceDiagram
    participant User as 提问人 (User)
    participant Graph as LangGraph (StateGraph)
    participant Hub as oda-hub (Release Workbench)
    participant Owner as 域审批人 (Admin / Owner)

    User->>Graph: 提交 Path B/C 需求 (新建指标 / 加工表 / 公开 BI)
    Graph->>Graph: compile_or_draft -> guardrails (Gate 3 AST 校验)
    Graph->>Hub: submit_release_bundle(stage, applicant_id)
    Graph-->>User: interrupt() 挂起并持久化 Checkpoint (释放 Worker)

    Owner->>Hub: decide_release(bundle_id, approver_id, decision)
    Hub->>Hub: 校验角色 (Admin) 与 SoD (approver_id != applicant_id)
    alt 审批通过 (approve)
        Hub-->>Graph: Command(resume={decision: approve})
        Graph->>Hub: atomic_commit (晋升指标 / 落盘作业血缘 / 发布 BI)
        Graph-->>User: 推进下一阶段或返回最终交付结果
    else 审批驳回 (reject)
        Hub-->>Graph: Command(resume={decision: reject, comment})
        Graph->>Graph: 记录 Badcase 并回流 compile_or_draft 局部重修 (超上限则终止归档)
    end
```

---

## 4.3 权限收紧原则、极简双角色 Tool RBAC 与执行沙箱

### 1. 前期权限收紧：全系统禁止物理删除（No Physical Delete）
为避免级联破坏血缘关系、丢失审计证据或引发误删恢复难题，**MVP 及前期版本全系统不开放物理删除能力**：
- **SQL 层**：`SqlEnginePort` 在 AST 层硬拦截 `DROP`、`DELETE`、`TRUNCATE`、`ALTER ... DROP`；
- **后台与 API 层**：资产、指标、策略、黑名单、LLM 配置与会话均不提供 `DELETE` 物理删除接口，统一使用 `status = disabled | offline | archived` 软下线/软归档。

### 2. 厂商中立的 Tool / Skill 分组与物理拆分

| 分组 | 标准 Tool / Skill 列表 | 风险等级 | 说明 |
|---|---|---|---|
| **A. 目录与血缘（控制面）** | `hub_recall_context`、`hub_get_schema`、`hub_get_sample`、`hub_get_lineage` | `READ` | 按后台黑名单实时过滤 |
| **B. 语义层（控制面）** | `hub_resolve_metric`、`hub_compile_query`、`hub_draft_metric` | `READ / WRITE_DRAFT` | 查口径、枚举字典与确定性编译 SQL |
| **C. 沙箱探查（执行面）** | `query_skill`（`explain_sql`、`sandbox_run_sql`、`check_quality`） | `READ` | 强制经方言 AST 校验、黑名单校验与超时熔断 |
| **D. 草稿准备（执行面）** | `ingestion_skill`、`batch_job_skill`、`stream_job_skill`、`bi_skill`（草稿态接口） | `WRITE_DRAFT` | 只写草稿态（含数据接入配置、DDL、作业与 BI 草稿），不影响生产与公开目录 |
| **E. 生产发布（执行面）** | `commit_metric`、`publish_ingestion`、`publish_job`、`online_schedule`、`publish_bi` | `WRITE_PROD` | **对对话 Agent 物理不可见**，仅在审批通过后由 `atomic_commit` 触发 |

### 3. 双角色 Tool RBAC

面向垂直数据团队，采用简洁清晰的 **2 个核心角色**：

| 角色 | 允许工具范围 | 核心职责 |
|---|---|---|
| **`User`（普通使用方）** | Group A + B + C + D（只读探查、私有 BI 草稿、发起 `Release Bundle` 草案） | 业务/分析师/研发提需求、查数、起草资产与提交审批；**物理屏蔽 Group E 生产发布工具** |
| **`Admin / Owner`（管理员/审批人）** | 除 `User` 能力外，拥有 **Release Workbench 审批权** 与后台管理权限（目录/指标/黑名单/LLM/会话运维） | 审批 `Release Bundle`（SoD 开关生产默认开启 `approver != applicant`，单人本地开发可关闭）、维护黑名单与模型配置 |

### 4. 独立执行沙箱（`SandboxPort`）
- **SQL 探查沙箱**：经 `SqlEnginePort` 只读与黑名单校验 → 注入 `LIMIT` → 通过临时凭证直连目标方言只读引擎 → 超时强制 `KILL QUERY`。
- **Python 分析沙箱**：基于容器/隔离进程运行（禁外网与宿主机挂载，限 CPU/内存/时长）；**代码生成阶段仅向 LLM 喂入前 5 行脱敏样本**（只需知道字段结构），全量数据仅在沙箱实际执行时注入，既省 Token 又防止敏感明细进入模型上下文。

---

## 4.4 开放领域技能包（`SkillRegistryPort` · 兼容 `SKILL.md` 规范）

区分**原子 Tool（§4.3，执行手脚）**与**领域 Skill 包（`skills/<name>/SKILL.md` + `scripts/` + `references/`，封装行业口径规范、SOP 手册与模板）**：
1. **渐进式加载**：`intake` 阶段仅加载已启用 Skill 的 `name + description`；命中场景（如电商留存分析、Flink 调优）后再动态加载完整 `SKILL.md` 与模板；
2. **双向生产闭环**：Skill 指导 Agent 通过 Hub API 召回上下文、通过 SPI Adapter 执行任务，并将产出的口径/逻辑/案例回流写入后台数据池；
3. **安全不旁路**：Skill 内附带脚本强制走 `SandboxPort`，仍受双角色 Tool RBAC、禁止删除与黑名单约束。

---

## 4.5 记忆体系与 4 类运行时持久化存储矩阵

> **重要工程原则**：慢变配置（目录、指标、黑名单）在 MVP 可走 `data_pool/*.yaml`，但**会话历史、Checkpoint、多轮摘要与个人/组织记忆均属于运行时动态状态，从 MVP 第一天起就必须落持久化数据库（MVP 默认本地单文件 SQLite `oda_runtime.db`，生产切 PostgreSQL），绝不仅存内存**。

### 1. 四类运行时持久化存储矩阵（含实现状态）

| 数据类型 | 持久化载体（MVP → 生产） | 实现状态 | 写入方与读取场景 |
|---|---|---|---|
| **① 人类对话存档**<br>`sessions` + `task_messages` | SQLite (`oda_runtime.db`) → PostgreSQL（SQLAlchemy） | ✅ `task_messages` 纯文本存档已实现<br>🚧 `sessions` 表、富结构字段（`trace_id`/`sql`/`chart_spec`）与 `GET /api/sessions` 回放接口规划中 | **后端统一落盘**（绝不依赖前端回调，防断网丢消息）；规划补齐会话元数据与富结构消息，供前端历史列表与审计回放 |
| **② LangGraph 图状态断点**<br>`lg_checkpoints` + `lg_writes` | `SqliteCheckpointSaver` → `AsyncPostgresSaver` | ✅ `SqliteCheckpointSaver` 已实现（支持跨重启恢复）<br>🚧 `AsyncPostgresSaver` 与 Checkpoint TTL 清理规划中 | 绑定 `thread_id` 自动持久化每步图状态，支持 `interrupt()` 跨小时/跨天挂起恢复与服务重启不丢任务 |
| **③ 多轮上下文滑动摘要**<br>`session_turn_summaries` | SQLite → PostgreSQL | ✅ 读写闭环已实现（`query_enhance` 读近 5 轮、`chitchat` 读近 20 轮）<br>🚧 长会话摘要压缩与归档裁剪规划中 | 每轮结束由 `archive_memory` 记录 **原问题 + 改写问句 + 口径/计划 + 关键数字结论**，防 Token 爆炸并支撑多轮指代追问与会话回顾 |
| **④ 个人长期记忆与组织经验**<br>`user_preferences` + `memory_cases` | SQLite → PostgreSQL（规划对齐 LangGraph `BaseStore`） | 🚧 表结构与驳回写入已建；**命名空间隔离、消费召回注入、`user_preferences` 写入入口、双层过期失效与统一审批门禁均在 v0.2 规划中** | 详见下方 §4.5.2 与 §4.5.3（解决当前 `memory_cases` 只写不读与陈旧案例污染问题） |

### 2. 记忆写入门禁与命名空间隔离（复用 `ReleaseBundle`）

所有**影响团队他人的记忆与案例变更**一律视为生产知识资产，**不另起审批流，直接复用 §4.2 的 `ReleaseBundle` + 域 Owner 审批 + SoD**：

| 作用域 / 命名空间 | 影响范围 | 门禁策略 |
|---|---|---|
| **个人私有记忆**<br>`personal:{user_id}`（偏好与个人案例） | 仅提问人本人 | **仅过系统自动护栏（免人工审批）**：强制经过 `redact_sensitive` 脱敏 + 黑名单/敏感列拦截，严禁写入明文密钥或 L3/L4 敏感字段 |
| **组织共享案例与记忆**<br>`org:{domain}`（个人案例晋升、团队 Few-Shot SQL、业务避坑规则） | 影响业务域所有成员 | **复用统一 `ReleaseBundle` 双重门禁**：<br>1. **前置自动门禁**：脱敏扫描 + `SqlglotValidator` 校验 SQL 合法、无黑名单表与敏感列；<br>2. **域 Owner 审批 + SoD**：提交 `ReleaseBundle(artifact_type="org_memory_case")`，由对应域 `Owner/Admin` 审批（`approver != applicant`），通过后由 `atomic_commit` 写入 `org:{domain}` 生效 |
| **特例：审批驳回沉淀的 Badcase** | 域内共享避坑规则 | 驳回意见本身由域 `Owner/Admin` 签署，直接记录 `approved_by = approver_id` 经自动脱敏后写入 `org:{domain}`，避免同一审批人二次自审 |

### 3. `memory_cases` 双层过期失效与消费闭环（No-Delete）

为防止旧口径 SQL 或已变更表结构的历史案例反向污染生成结果，`memory_cases` 扩展治理字段 `namespace`、`referenced_urns`、`metric_versions`、`status`（`active | stale | expired | archived`，遵循禁物理删除）、`expires_at`、`last_used_at`、`hit_count`，执行**双层失效**：

1. **时间过期（Sliding TTL）**：个人案例默认 90 天、组织共享案例默认 180 天未命中（`expires_at < now`）自动标为 `expired`；每次被成功复用且执行通过时刷新 `last_used_at`、`hit_count += 1` 并顺延 `expires_at`。
2. **元数据变更主动失效（Event-driven，优先级高于 TTL）**：
   - **写时主动失效**：`atomic_commit` 晋升新指标版本（`metrics.yaml` `version` 递增）、物理镜像同步触发 `drift_warning=true`、表下线或新增黑名单规则时，按 `referenced_urns` / `metric_versions` 将受影响案例批量标为 `status = stale`；
   - **读时惰性校验**：召回注入 `sql_generate.md` 前二次比对当前指标版本与黑名单，不一致立即标 `stale` 并剔除。
3. **消费闭环**：仅 `status = active` 且通过校验的案例参与混合检索（与 v0.2 领域知识库复用同一套 `HybridRrfRetriever`），按 Top-K 注入 `sql_generate.md`。

### 4. 记忆与知识库五层逻辑模型

| 层级 | 内容 | 抽象接口 | 实现状态 | 默认实现与演进 |
|---|---|---|---|---|
| **① 工作记忆** | 会话消息流、当前路径、草稿中间态 | LangGraph `BaseCheckpointSaver` | ✅ 已实现（SQLite） | 单机 SQLite → 生产 Postgres |
| **② 实时上下文** | 集群负载、作业运行态 | 执行面实时 Adapter | 🚧 规划中（v0.3） | 实时 API（**严禁进向量库**） |
| **③ 结构化知识** | 业务术语、指标字典、表目录、统一血缘 | Hub 仓储（`HubRepository`） | ✅ 已实现（YAML） | MVP `data_pool/*.yaml` → 生产 PostgreSQL |
| **④ 案例与文档记忆** | 历史黄金 SQL、**被驳回的 Bad Case**、业务 FAQ、看板口径 | `MemoryStore` + `HybridRrfRetriever` | 🚧 规划中（v0.2） | 内存向量+BM25 RRF → `pgvector` → 独立向量库 |
| **⑤ 用户记忆** | 个人常用 `domain` 标签、默认交付形态、口径习惯 | `UserPreference` KV | 🚧 表已建，缺写入入口 | `user_id` KV 直查（SQLite → Postgres） |
