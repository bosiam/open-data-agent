# AGENTS_zh.md — Open Data Agent 仓库协作与门禁地图

[English](AGENTS.md) | 中文版

> 本文件严格控制在 **60 行以内**（只做地图，不做百科全书）。凡可机检约束，一律下沉至 API、`pyproject.toml`、`scripts/checks/` 与 AST 测试（`tests/unit/test_architecture_boundaries.py`、`test_state_machine_doc_sync.py`、`test_asset_mutation_unit.py`）。

## 1. 仓库地图
- `packages/oda-core/` — 公共 Pydantic 模型、SPI `Protocol`、`SecretCipher`、`SqlglotValidator`、`DefaultPolicyEngine`（零厂商/框架耦合）。
- `packages/oda-hub/` — 控制与上下文面（`YamlFileHubRepository`、`InProcessHubClient`、FastAPI `app.py`）。
- `packages/oda-agent/` — LangGraph `StateGraph`、SQLite 运行时存储与断点、`BuiltinLangChainRouter`。**严禁直接 `import oda_hub`。**
- `packages/oda-adapters/` — 可插拔 SPI 适配器（`SqliteQueryAdapter`、Mock 栈、Tracing）。
- `docs/` — 模块化架构文档（`docs/README.md` 索引 `01`~`06`；唯一路线图真相源：`docs/06-mvp-roadmap.md`；黄金验收基线：`docs/specs/mvp-v0.1-golden-cases.md`）。
- `docs/engineering/` — 改动图节点或测试前必读：`nodes-dependency-analysis.md`、`mock-strategy-guide.md`、`eval-report.md`、`harness-changelog.md`、`commit-retrospective-and-paradigm-audit.md`。

## 2. 交付前必跑门禁命令
```bash
uv run ruff check .                          # Lint + Bandit 安全(S) + 圈复杂度(C901<=12)
uv run mypy packages                         # 严格静态类型检查
uv run pytest -v                             # L1 单测 + AST/行数/图同步门禁 + L2 契约 + L3 集成
uv run python scripts/checks/run_all.py      # 自定义仓库/提交检查总入口（本地可加 --full 一键全跑）
uv run python tests/evals/run_live_eval.py   # L4 真实模型评测（发布前或改动 Agent/Prompt 时本地执行）
```

## 3. 项目专属红线（7 条高杠杆约束）
1. **包边界隔离与单文件行数上限**：`oda-agent` 绝不 `import oda_hub`；`oda-core` 绝不引入厂商/Web/编排框架 SDK；`packages/**/*.py` 受 AST 行数上限门禁约束（默认 ≤ 700 行，`graph.py` 装配壳 ≤ 300 行，B 类离线回退正则物理隔离在 `offline_fallback.py`）。
2. **禁止物理删除**：绝不注册 `@app.delete` 路由，只读 SQL 硬拦截 `DROP/DELETE/TRUNCATE`。
3. **零密钥入库**：严禁提交 `.env`、真实 API Key 或数据库明文密码。
4. **正向 AST 白名单与写目标 Fail-Closed**：SQL/DDL 校验采用正向 `AllowedStatement` 白名单（`SELECT` / `CREATE_TABLE` / `EXPRESSION`），拒绝 `exp.Command` 并保留语义错误码（`NO_DELETE_VIOLATION` / `READONLY_VIOLATION`）；写/建表操作无法唯一解析目标 OLAP 数据源时必须 Fail-Closed（严禁静默回落演示 `sqlite`）。
5. **生产→消费→副作用三端闭环**：新增 `AgentState` 字段、召回元数据或 `interrupt` 类型时，测试必须同时断言三端（上游写入、下游/`SpyChatModel` Prompt 消费、次轮持久化副作用），并巡检 `graph.py`、`prompts/*.md`、`app.py`、`oda_cli.py`、`docs/03`。
6. **单一真相源与双语同步**：路线图进度仅维护在 `docs/06-mvp-roadmap.md`（不再维护第二份进度表，不在 `README*`/`docs` 手写易腐测试计数）；修改文档时自动同步配对中英文文件（`AGENTS.md` ↔ `AGENTS_zh.md`、`README.md` ↔ `README_en.md`）。
7. **Spec 先行、单用途切片与双轨验收**：凡新增 `IntentType`、`Port`/Schema 或触及 ≥ 3 个图节点前必先产出 1 页 Spec；每个提交只做 1 类事（功能/重构/文档/工具链不混包，常规功能 ≤ 400 行核心代码）并写清 `Why:`；离线 CI 以 `SpyChatModel` 契约测试兜底，发布前本地补跑真实 CLI/LLM 冒烟。
