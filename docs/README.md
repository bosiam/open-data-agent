# Open Data Agent 设计文档目录

欢迎查阅 `open-data-agent` 架构设计与实施规范文档。全部文档按 **“总体哲学 → 后台数据池 → Agent 编排与 SQL → 安全与门禁 → SPI 契约与模型 → MVP 路线与验收用例”** 递进组织。

---

## 文档索引与推荐阅读顺序

| 序号 | 文档 | 核心内容 | 适合读者 |
|---|---|---|---|
| **01** | [01-architecture-overview.md](01-architecture-overview.md) | 定位与双收敛、骨架 vs 血肉、Hub-and-Spoke 统一后台模型、Modular Monolith 分包、LangGraph/LangChain 边界 | 全员必读 |
| **02** | [02-control-hub-and-context.md](02-control-hub-and-context.md) | 统一后台数据池三路汇聚、物理/业务双表防覆盖隔离、元数据上下文渐进召回、会话/LLM（加密 Key）/RBAC 黑名单治理 | 后端 / 平台 / 架构师 |
| **03** | [03-agent-orchestration-and-sql.md](03-agent-orchestration-and-sql.md) | 三路径主流程图、异动并行诊断子图、双轨 SQL 生成与 L1/L2/L3 校验自愈（含 Calcite 定位）、SSE 流式事件契约 | Agent / 算法 / 数据研发 |
| **04** | [04-governance-and-memory.md](04-governance-and-memory.md) | 三类门禁统一收口、Release Bundle 异步时序与 SoD、前期禁止物理删除策略、Tool RBAC、开放 Skill 包、五层记忆 | 安全 / 治理 / 产品 |
| **05** | [05-spi-data-model-and-deploy.md](05-spi-data-model-and-deploy.md) | 全模块 SPI 抽象矩阵、中立 ER 模型与状态机、并发容错降级、无状态部署与开源仓库目录规范 | 架构师 / 贡献者 |
| **06** | [06-mvp-roadmap.md](06-mvp-roadmap.md) | MVP 承重墙 vs 延后项、极简 6 表边界、M0 → M3/v1.0 四阶段迭代计划 | 项目管理 / 核心研发 |
| **Spec** | [specs/mvp-v0.1-golden-cases.md](specs/mvp-v0.1-golden-cases.md) | **M0/M1 验收基线**：10 个 Golden Acceptance Cases 精确执行路径与确定性断言 | 研发 / QA |
| **Cases** | [specs/ecommerce-20-cases.md](specs/ecommerce-20-cases.md) | **业务场景库**：20 个电商典型数据需求场景（覆盖即席/BI/API/标签/特征/ETL/异动） | 产品 / Eval 评测 |

---

## 分角色快速路径

- **首次了解项目**：`01` → `06` → `specs/mvp-v0.1-golden-cases.md`
- **参与后端/后台开发**：`01` → `02` → `05` → `06`
- **参与 LangGraph / NL2SQL 开发**：`01` → `03` → `04` → `specs/mvp-v0.1-golden-cases.md`
- **贡献新适配器（Adapter）或行业 Skill**：`01` → `04 (§4.4)` → `05 (§5.1)`
