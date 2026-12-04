# 04. 审批门禁、安全治理与记忆体系

> 上一篇：[03. LangGraph 编排与 SQL 全链路](03-agent-orchestration-and-sql.md) ｜ 下一篇：[05. SPI 接口、数据模型与部署规范](05-spi-data-model-and-deploy.md)

---

## 4.1 SOP 全链路审批与门禁统一分类总览

全链路所有拦截、追问与审批动作统一归口为三大类：

| 分类 | 触发环节 | 具体拦截 / 审批项 | 裁决方 / 审批人 | 处理方式 |
|---|---|---|---|---|
| **一、系统自动门禁**<br>（Auto Guardrails） | `context_match` / `sql_validate` / `guardrails` | 1. **上下文与数据黑名单**：命中禁用表、L3/L4 敏感字段；<br>2. **SQL 与删除禁令**：禁止任何物理删除（`DROP/DELETE/TRUNCATE`）及探查态写操作；<br>3. **成本与质量护栏**：`EXPLAIN` 扫描超阈值、沙箱结果全空或异常暴跌。 | **规则引擎自动裁决**<br>（由后台策略驱动，零人工打扰） | 黑名单/敏感字段直接阻断或脱敏；成本超限强制 `LIMIT` 降级试跑；异常标红附于草稿 |
| **二、同步对话介入**<br>（Sync `interrupt`） | `clarify` / `context_match` | 1. **严重歧义澄清**：核心指标/时间缺失且无个人偏好默认值；<br>2. **口径冲突确认**：个人非标习惯偏离组织标准口径。 | **需求提问人本人** | 对话态同步 `interrupt()` 追问，用户补充后立即继续 |
| **三、异步发布门禁**<br>（Single `Release Bundle`） | `release_gate`（仅路径 B/C，路径 A 免审） | **统一合并为一张审批单**，按需覆盖：<br>• 新指标口径注册（路径 C）；<br>• 物理建表 DDL 与计算/调度作业上线；<br>• 对外指标 API 注册发布；<br>• 公开 BI 看板分享；<br>• 用户标签人群包 / 特征组生产上线。 | **管理员 / 审批人（`Admin/Owner`）**（可按 `domain` 标签路由或对接外部审批流） | 异步 `interrupt()` 挂起释放 Worker；审批通过原子生效；驳回带意见退回草稿修正 |

---

## 4.2 Release Bundle 异步挂起与恢复时序图（含可配置 SoD 职责分离）

```mermaid
sequenceDiagram
    actor User as 申请人 (User)
    participant GW as FastAPI Gateway
    participant AG as oda-agent (LangGraph)
    participant HUB as oda-hub (数据池 & Checkpointer)
    actor Admin as 审批人 (Admin/Owner)

    User->>GW: 发起数据交付需求 (路径 B/C)
    GW->>AG: ainvoke(input, thread_id)
    Note over AG: 全自动备齐 口径草案 + DDL + 作业草稿 + BI预览 + 护栏报告
    AG->>HUB: 持久化 ReleaseBundle (status=PENDING, domain)
    HUB->>Admin: NotificationPort 推送审批卡片 (含预览链接与成本预估)
    AG-->>HUB: interrupt(bundle) 保存断点快照并释放 Worker

    Admin->>GW: 在 Workbench 或外部审批流点击「通过/驳回」
    GW->>GW: 校验幂等键与 SoD (生产默认开启 approver != applicant, 本地开发可关闭)
    GW->>AG: ainvoke(Command(resume=decision), thread_id)
    alt 审批通过
        AG->>HUB: atomic_commit (指标生效 + Skills发布作业/BI + 血缘上报)
        HUB-->>User: 推送交付完成链接与资产归档通知
    else 审批驳回
        AG->>AG: 根据驳回意见回到草稿节点修正 (或终止并沉淀 Bad Case)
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

### 3. 极简双角色 Tool RBAC（垂直场景去冗余）

针对垂直数据团队，收敛为 **2 个核心角色**（不引入复杂的 5 角色矩阵与行级 RLS 引擎）：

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

> **重要工程原则**：慢变配置（目录、指标、黑名单）在 MVP 可走 `data_pool/*.yaml`，但**会话历史、Checkpoint、多轮摘要与个人记忆均属于运行时动态状态，从 MVP 第一天起就必须落持久化数据库（MVP 默认本地单文件 SQLite `oda_runtime.db`，生产切 PostgreSQL），绝不仅存内存**。

### 1. 四类运行时持久化存储矩阵

| 数据类型 | 持久化载体（MVP → 生产） | 写入方与读取场景 |
|---|---|---|
| **① 人类对话存档**<br>`sessions` + `task_messages` | SQLite (`oda_runtime.db`) → PostgreSQL（SQLAlchemy） | **后端统一落盘**（绝不依赖前端回调，防断网丢消息）；保存完整回答、图表与执行轨迹，供前端历史列表与审计回放 |
| **② LangGraph 图状态断点**<br>`checkpoints` | `AsyncSqliteSaver` → `AsyncPostgresSaver` | 绑定 `thread_id` 自动持久化每步图状态，支持 `interrupt()` 跨小时/跨天挂起恢复与服务重启不丢任务 |
| **③ 多轮上下文滑动摘要**<br>`session_turn_summaries` | SQLite → PostgreSQL | 每轮结束由 `archive_memory` 生成精炼摘要（**原问题 + 口径/计划 + 关键数字结论**），下游 `query_enhance` 仅取最近 5 轮，防 Token 爆炸同时支撑“那华北呢”等指代追问 |
| **④ 个人长期记忆与组织经验**<br>`user_preferences` + `memory_cases` | LangGraph `BaseStore`（SQLite → `AsyncPostgresStore`） | 个人私有命名空间 `(user_id, "personal_prefs" \| "personal_cases")`；组织共享命名空间 `(domain, "org_shared")`（含审批驳回沉淀的 Bad Case）；个人案例需脱敏并经 `Admin/Owner` 确认后晋升为组织记忆 |

### 2. 记忆与知识库五层逻辑模型

| 层级 | 内容 | 抽象接口 | 生产 / 单机默认实现 |
|---|---|---|---|
| **① 工作记忆** | 会话消息流、当前路径、草稿中间态 | LangGraph `BaseCheckpointSaver` | 生产 Postgres / 单机 SQLite |
| **② 实时上下文** | 集群负载、作业运行态 | 执行面实时 Adapter | 实时 API（**严禁进向量库**） |
| **③ 结构化知识** | 业务术语、指标字典（`DataLogicAsset`）、Join 图谱 | Hub 关系型数据池 | MVP `data_pool/*.yaml` → 生产 PostgreSQL |
| **④ 案例与文档记忆** | 历史需求、最终 SQL、**被驳回的 Bad Case**、建模文档 | `MemoryStore` + 3 级演进检索 | Level 0 BM25 → Level 1 `pgvector` → Level 2 独立向量库 |
| **⑤ 用户记忆** | 个人常用 `domain` 标签、默认交付形态、口径习惯 | `MemoryStore` (`UserPreference`) | `user_id` KV 直查（SQLite → Postgres） |
