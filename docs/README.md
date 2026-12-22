# Open Data Agent 设计文档目录

欢迎查阅 `open-data-agent` 架构设计与实施规范文档。全部文档按 **“总体哲学 → 后台数据池 → Agent 编排与 SQL → 安全与门禁 → SPI 契约与模型 → MVP 路线与验收用例”** 递进组织。

---

## 文档索引与推荐阅读顺序

| 序号 | 文档 | 核心内容 | 适合读者 |
|---|---|---|---|
| **01** | [01-architecture-overview.md](01-architecture-overview.md) | 定位与双收敛、骨架 vs 血肉、控制/执行双平面架构图、Pull+Push 血缘汇聚与 Modular Monolith 分包 | 全员必读 |
| **02** | [02-control-hub-and-context.md](02-control-hub-and-context.md) | 统一数据源与 Excel 上传、物理/业务双表防覆盖隔离、3 级检索演进、YAML→DB 仓储演进与治理 API | 后端 / 平台 / 架构师 |
| **03** | [03-agent-orchestration-and-sql.md](03-agent-orchestration-and-sql.md) | 四大执行通道与三路径主流程图、意图驱动按需召回矩阵、多方言 SQL 与异构数据接入、异动并行诊断子图、SSE 事件契约 | Agent / 算法 / 数据研发 |
| **04** | [04-governance-and-memory.md](04-governance-and-memory.md) | 三类门禁统一收口、Release Bundle 异步时序与可配置 SoD、禁删与双角色 Tool RBAC、4 类运行时持久化记忆 | 安全 / 治理 / 产品 |
| **05** | [05-spi-data-model-and-deploy.md](05-spi-data-model-and-deploy.md) | 全模块 SPI 抽象矩阵、中立 ER 模型与状态机、OTel/Langfuse 追踪、并发降级与开源仓库目录规范 | 架构师 / 贡献者 |
| **06** | [06-mvp-roadmap.md](06-mvp-roadmap.md) | MVP 承重墙 vs 延后项、M0/M1 已交付状态（`v0.1.0`）与 M2/M3 迭代路线 | 项目管理 / 核心研发 |
| **Spec** | [specs/mvp-v0.1-golden-cases.md](specs/mvp-v0.1-golden-cases.md) | **M0/M1 验收基线**：L1–L4 测试金字塔与 12 个 Golden Acceptance Cases 实测验收记录 | 研发 / QA |
| **Spec** | [specs/v0.2-governance-policy-engine.md](specs/v0.2-governance-policy-engine.md) | **v0.2 声明式规则引擎规范**：`governance_rules.yaml`、`PolicyEnginePort`、三段式策略关卡与 `RC-01`–`RC-10` 验收基线 | 架构师 / 研发 / QA |
| **Cases** | [specs/ecommerce-20-cases.md](specs/ecommerce-20-cases.md) | **业务场景库**：22 个电商典型数据需求场景（覆盖即席/BI/API/标签/特征/Excel/数据接入/异动） | 产品 / Eval 评测 |
| **Eval** | [engineering/eval-report.md](engineering/eval-report.md) | **量化评测与 Badcase 报告**：15 项 0-Token 量化指标（Recall@K / 准确率 / 护栏 / Skill 路由）与 `BC-01`~`BC-05` 归因 | 研发 / QA / 算法 |
| **Nodes** | [engineering/nodes-dependency-analysis.md](engineering/nodes-dependency-analysis.md) | **15 节点依赖与状态读写矩阵**：每个节点的 `AgentState` 读写契约、Port/LLM/Prompt 依赖与测试难度 | Agent 研发 / 重构 |
| **Testing** | [engineering/mock-strategy-guide.md](engineering/mock-strategy-guide.md) | **测试可信度分层与 Mock 红线**：L1–L4 真实度矩阵、`SpyChatModel` 规范与 5 条测试红线 | 全员 / QA |
| **Reliability** | [engineering/llm-reliability-and-guardrails.md](engineering/llm-reliability-and-guardrails.md) | **LLM 不稳定性工程治理与确定性防线**：4 类 LLM 故障模式防御矩阵、有界自愈/防旁路链路与生产化加固清单 | 架构师 / Agent 研发 |
| **Audit** | [engineering/commit-retrospective-and-paradigm-audit.md](engineering/commit-retrospective-and-paradigm-audit.md) | **Commit 历史工程复盘与范式审计**：全量 18 次提交的批量改动量化分析、设计 vs 执行根因归因与纠偏方案 | 架构师 / 维护者 |
| **Changelog** | [engineering/harness-changelog.md](engineering/harness-changelog.md) | **工程演进日志**：踩坑根因下沉表与工作流/Lint/测试规范迭代记录（仓库协作约定见 [AGENTS_zh.md](../AGENTS_zh.md) / [AGENTS.md](../AGENTS.md)） | 研发 / 维护者 |

---

## 分角色快速路径

- **首次了解项目**：`01` → `06` → `specs/mvp-v0.1-golden-cases.md`
- **参与后端/后台开发**：`01` → `02` → `05` → `06`
- **参与 LangGraph / NL2SQL 开发**：`01` → `03` → `04` → `specs/mvp-v0.1-golden-cases.md`
- **贡献新适配器（Adapter）或行业 Skill**：`01` → `04 (§4.4)` → `05 (§5.1)`
