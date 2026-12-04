# 06. MVP 简化边界与四阶段迭代计划

> 上一篇：[05. SPI 接口、数据模型与部署规范](05-spi-data-model-and-deploy.md) ｜ 验收基线：[specs/mvp-v0.1-golden-cases.md](specs/mvp-v0.1-golden-cases.md)

---

## 6.1 MVP 裁剪原则：Interface-First, Implementation-Thin

前五篇定义的是保证长期不返工的**终局可扩展骨架**；MVP 实施阶段**绝不一次性堆满全量表与外部适配器**，而是依托 **“双平面解耦 + 模块化单体 + 单组织双角色”** 模式，把第一版做薄、做稳、零外部重型依赖即可端到端跑通。

| 维度 | MVP 必须守住的“承重墙”（Day 1 钉死） | MVP 狠心简化/延后的能力（靠 SPI 后续零重构补齐） |
|---|---|---|
| **1. 交互与分包** | `oda-agent` 与 `oda-hub` 物理分包，控制面强制走 `HubClient`（MVP 注入 `InProcessHubClient`），执行面走 Skills → SPI Adapter | 暂不拆成多进程/K8s 微服务；MCP Server 暴露延后至 v0.2 |
| **2. 需求与路径** | **只做 2 类需求**：**即席查询（路径 A）+ BI 看板（路径 A / 单门禁发布）**（覆盖《20 案例卡》前 11 例） | 数据 API、用户标签、特征工程、生产流/批作业、定时调度、异动并行诊断子图全部延后至 v0.2~v0.3 |
| **3. 数据池与持久化** | 慢变配置通过 `HubRepository` 先走 `YamlFileHubRepository`（`data_pool/*.yaml` + `drafts/` 独立追加，零向量库）；**会话、Checkpoint、滑动摘要与个人记忆从 MVP 起直接落本地 SQLite (`oda_runtime.db`)** | 暂不写后台前端 CRUD 表单、暂不上独立向量库/ES/Redis；**等 Agent 流程稳定后**无缝切换为 `SqlAlchemyHubRepository`（Postgres）与 Level 1 `pgvector` |
| **4. 编排与安全** | LangGraph 极简 6 节点 `StateGraph` + 意图按需召回 + `SqlglotValidator`（L1 多方言/只读/禁删/黑名单）+ 双角色 RBAC + 可配置 SoD；MVP Key 走 `.env` 读取 | 暂不做多轮复杂自愈（先支持 1 次自动改写 + 清晰报错）；不强依赖 Embedding 模型（Level 0 BM25 + 别名匹配）；L2 Calcite Sidecar 与外部审批流延后 |
| **5. 统一后台 UI** | **MVP v0.1 不重做后台界面**：数据池直接编辑 `data_pool/*.yaml` 或调极简 FastAPI 接口，仅提供最小对话测试入口 + Release 审批 API/极简页 | 完整 Web 管理后台（目录/指标可视化 CRUD + DB 加密 Key 管理 + 会话控制 + 黑名单配置）在流程验证通过后的 **M1.5 / M2** 无缝切入 |

---

## 6.2 四阶段迭代路线（M0 → v1.0 开源版）

```mermaid
flowchart LR
    M0["M0 第1周: 新仓库骨架与10 Golden Cases"] --> M1["M1 第2-4周: MVP v0.1 文件数据池+Agent核心闭环"]
    M1 --> M2["M2 第5-8周: v0.2 切DB管理后台+外部Adapter+API"]
    M2 --> M3["M3 第9-12周: v0.3 诊断/记忆/Skill与开源v1.0"]
```

| 里程碑 | 周期定位 | 范围与核心交付（全程保持厂商中立） | 验收标准（Done Criteria） |
|---|---|---|---|
| **M0 · 骨架与基准** | 第 1 周 | 1. 确认 **10 个 Golden Cases**（[mvp-v0.1-golden-cases.md](specs/mvp-v0.1-golden-cases.md)）；<br>2. 在 `open-data-agent/` 搭建 `oda-core`、`oda-hub`、`oda-agent`、`oda-adapters` 四包骨架与最小 SPI `Protocol`（含 `HubClient`、`HubRepository`、`IngestionPort`）；<br>3. 建立 `data_pool/` 电商种子 YAML（数据源、双表镜像/覆盖、指标、黑名单）与 `tests/contract/` 契约测试。 | `pytest` 跑通 SPI 契约测试、YAML 双表防覆盖与 No-Delete 单测；零硬编码密钥。 |
| **M1 · MVP v0.1（文件池 + Agent 闭环）** | 第 2~4 周 | 1. 交付 **`YamlFileHubRepository`** 与 `InProcessHubClient`（支持手工改 YAML、OpenAPI 上报写入、Agent 回流写 `drafts/`，零向量库/Embedding 依赖；会话/Checkpoint/个人记忆落本地 SQLite）；<br>2. 交付 **LangGraph 6 节点核心**（含 `query_enhance` 绝对时间归一化、意图驱动召回、L1 多方言 AST 护栏、只读沙箱、`interrupt()/Command` 单门禁与可配置 SoD）；<br>3. 提供极简对话与审批测试入口，跑通即席查询 + 私有/公开 BI 草稿。 | 跑通案例 01~11（路径 A 免审直出 + 口径/BI 单门禁 + Agent 回流 `drafts/`），4 个安全/禁删/SoD 负向用例 100% 拦截。 |
| **M2 · v0.2（切 DB 后台 + Excel 上传 + 生产 Adapter）** | 第 5~8 周 | 1. **文件池无缝切换 DB 后台**：上线 `SqlAlchemyHubRepository`（SQLite/Postgres）+ Web 管理后台（数据源连接/目录/指标/黑名单 CRUD、**Excel/CSV 上传自动落表**、会话查看/取消、LLM Fernet 加密 Key 与 2 档路由、Release Workbench）；<br>2. 扩展出口：**指标数据 API 网关**；挂载首批生产外部 Adapter（`CatalogPort`/`LineagePort`/`QueryPort`/`BatchComputePort`/`BIPort`）；<br>3. 验证 `HttpHubClient` 拆分部署与 MCP Server 暴露。 | `data_pool/*.yaml` 一键导入 DB，**`oda-agent` 零改动**通过全部 M1 用例；跑通 Excel 上传分析、案例 12~15（API）与案例 19。 |
| **M3 · v0.3 / 开源 v1.0** | 第 9~12 周 | 1. 扩展：**异构数据接入（`IngestionPort` + `ingestion_skill`，如 MySQL → ClickHouse/Hive）**、标签/特征、`SchedulerPort` 调度适配器与异动并行诊断子图（案例 20）；<br>2. 开放 **`SkillRegistryPort`（热插拔行业 `SKILL.md` 技能包）**、上线 Level 1/2 向量案例记忆与 Bad Case 回流、可选 L2 SQL 静态校验 Sidecar、后台 Checkpoint Time-Travel Fork；<br>3. 完善 `docker-compose.quickstart.yml`、`20-Case Eval` CI 基准与 Adapter 开发指南，正式开源发布。 | 全量 20 案例 Eval 达标；新用户一条命令 5 分钟拉起独立演示环境。 |
