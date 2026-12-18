# AGENTS_zh.md — Open Data Agent AI-Native 开发与自治工作流地图

[English](AGENTS.md) | 中文版

> 本文件严格控制在 **100 行以内**（只做地图，不做百科全书）。凡是可机器校验的约束，一律下沉至 API、Lint（`pyproject.toml`）与 AST 架构测试（`tests/unit/test_architecture_boundaries.py`）。

## 1. 仓库地图
- `packages/oda-core/` — 公共 Pydantic 模型、SPI `Protocol`、`SecretCipher`、`SqlglotValidator`（零厂商/框架耦合）。
- `packages/oda-hub/` — 控制与上下文面（`YamlFileHubRepository`、`InProcessHubClient`、FastAPI `app.py`）。
- `packages/oda-agent/` — LangGraph `StateGraph`、SQLite 运行时存储与断点、`BuiltinLangChainRouter`。**严禁直接 `import oda_hub`。**
- `packages/oda-adapters/` — 可插拔 SPI 适配器（`SqliteQueryAdapter`、Mock 栈、Tracing）。
- `docs/` — 模块化架构文档（`docs/README.md` 索引 `01`~`06`；下版本 TODO 见 `docs/06-mvp-roadmap.md`；验收基线见 `docs/specs/mvp-v0.1-golden-cases.md`）。
- `docs/engineering/` — 改动图节点或测试前必读：`nodes-dependency-analysis.md`（15 节点状态读写矩阵）、`mock-strategy-guide.md`（L1–L4 Mock 红线）、`eval-report.md`（量化评测与 `BC-01`~`BC-05`）、`harness-changelog.md`（踩坑演进日志）。
- `features.json` — 单切片进度表（`todo | passing`），**每次只专注交付 1 个切片**。

## 2. 交付前必跑的 4 道硬门禁命令
```bash
uv run ruff check .                          # Lint + Bandit 安全(S) + 圈复杂度(C901<=12)
uv run mypy packages                         # 严格静态类型检查
uv run pytest -v                             # L1 单测 + AST 架构边界 + L2 契约 + L3 集成
uv run python tests/evals/run_live_eval.py   # L4 真实模型评测（改动 Agent/Prompt/LLM 时必跑）
```

## 3. 不可违背红线
1. **包边界隔离**：`oda-agent` 绝不 `import oda_hub`；`oda-core` 绝不引入厂商/Web/编排框架 SDK。
2. **禁止物理删除**：绝不注册 `@app.delete` 物理删除路由，只读 SQL 硬拦截 `DROP/DELETE/TRUNCATE`。
3. **零密钥入库**：严禁提交 `.env`、真实 API Key 或数据库明文密码。
4. **2 次失败熔断法则**：同一 Bug 连续修复 2 次仍未通过，立即停止堆补丁——`git reset --hard` 回滚至上一个绿灯提交，定位根因后干净重来。
5. **Harness 复利沉淀**：每次踩坑或重复错误必须下沉到更低一层的机器约束（API → Lint/AST → 测试），并记录至 `docs/engineering/harness-changelog.md`。
6. **跨文档与中英文自动同步**：修改任意文档后，必同步巡检所有兄弟文档一致性，并**自动同步中英文配对文档**（`AGENTS.md` ↔ `AGENTS_zh.md`、`README.md` ↔ `README_en.md`）。
7. **生产→消费→副作用闭环与五端巡检**：凡新增 `AgentState` 字段、召回元数据或 `interrupt` 类型，测试必须同时断言三端（上游写入、下游节点/`SpyChatModel` Prompt 消费、下一轮持久化副作用），并同步巡检五端消费者（`graph.py`、`prompts/*.md`、`app.py`、`oda_cli.py`、`docs/03` 实现状态表）。
8. **本地 Review 先行（禁止自动 push）**：所有代码与文档修改在跑完门禁后仅保留在本地，等人工 review 确认后再执行 `git commit / push`。
9. **真实入口冒烟 + 替代重构清理 + 用户文档当次同步**：改动 CLI/HTTP 入口前必须真实运行一次入口命令（不以 `tmp_path` 替代）；替代型重构必全局搜索清理旧路径；新增用户可见命令/参数/端点当次同步双语 `README`。
10. **模型字段先核对 + 人类文档去 AI 味**：跨模块访问 Pydantic/类字段前先读定义文件，不凭记忆猜测；面向人类读者的 `README`/`docs` 保持克制客观的工程表述，远程徽章统一单行 `<p><img></p>`。
11. **LLM 节点必有退出通道与口径对齐**：每个 LLM Prompt 必须提供显式拒答/原样返回通道（如 `CANNOT_ANSWER:`、新话题禁继承），严禁靠强制格式逼模型静默丢弃条件造假；下游总结节点只陈述已执行 SQL 的真实口径。
12. **代码管安全、LLM 管开放问答、对抗矩阵防打地鼠**：严禁为开放式自然语言问法堆叠单点 `if` 补丁——代码层负责脱敏取数与硬护栏，开放式问答走接地 Prompt（如 `meta_qa.md`），并按失败类型成批沉淀至 L4 对抗评测矩阵。
13. **能代劳必主动代劳验证**：凡 Agent 自己可执行的真实命令与端到端验证（包括带代理跑真实 CLI/LLM 用例），必须主动执行并直接呈交实测输出，不得把可自测的步骤推给用户手动验证。
14. **正向白名单、写操作目标 Fail-Closed 与语义错误码兼容**：SQL/DDL 安全校验采用正向 AST 白名单（`AllowedStatement`：`SELECT` / `CREATE_TABLE` / `EXPRESSION`），拒绝 `exp.Command` 等降级节点与非白名单语句，同时保留既有语义违规码兼容（`NO_DELETE_VIOLATION` / `READONLY_VIOLATION`）；写/建表操作若无法唯一解析目标 OLAP 数据源必须 Fail-Closed（严禁静默回落演示 `sqlite`）。

## 4. 免人工看代码 · 5 步自治交付循环
1. **切片与验收契约**：提出 1 个垂直切片 + 3~5 条可执行验收断言（含至少 1 条负向安全断言），由人类拍板（1 分钟）。
2. **红灯先行（TDD）**：先编写失败的测试，确认红灯后再写实现（防假测试）。
3. **按变更类型联动扩展测试范围**：
   - 新增 SPI 适配器 → 挂入 L2 `tests/contract/` 统一契约测试；
   - 新增安全/方言/策略规则 → 增补 L1 单测 + L3 负向 `GC-XX` + L4 真实模型校验；
   - 新增业务能力/节点/API → 增补 L1 + L2（若涉新 Port）+ L3 `GC-XX`（同步更新 `docs/specs/`）+ L4 真实模型场景。
4. **4 道机器门禁 + 独立只读 Reviewer 审计**：必须全绿通过 §2 的 4 道硬门禁（① `ruff` 安全与复杂度、② `mypy` 强类型、③ `pytest` L1/L2/L3 含 AST 架构边界、④ L4 真实模型评测），并由独立只读 Reviewer 审计 `git diff`（核查无硬编码作弊、无弱化断言、测试范围已同步扩展）。
5. **交付 Proof Bundle（验收证据包）**：仅向人类呈交精炼证据包：① 切片目标、② 测试范围增量、③ 4 道门禁结果、④ 独立 Reviewer 结论、⑤ 真实运行输出/GIF、⑥ `harness-changelog.md` 与 `features.json` 更新。Commit Message 必须写清 **Why**，而非仅列 **What**。
