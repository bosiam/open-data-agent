# 测试可信度分层与 Mock 使用红线指南

> **核心原则**：测试的价值在于发现真实故障，而不是凑通过数。**凡是本地零成本可真跑的组件（AST 校验、SQLite 数仓、YAML 数据池、Checkpoint 持久化、混合检索）一律真跑，严禁 Mock。**

---

## 一、四层测试金字塔与组件真实度矩阵

| 组件 / 依赖 | L1 单元测试 (`tests/unit/`) | L2 SPI 契约 (`tests/contract/`) | L3 图与网关 (`tests/integration/`) | L4 真实模型对抗 (`tests/evals/run_live_eval.py`) |
|---|---|---|---|---|
| **AST 护栏 (`SqlglotValidator`)** | **真实** | **真实** | **真实** | **真实** |
| **本地数仓 (`SqliteQueryAdapter`)** | 真实（`tmp_path`） | **真实** | **真实**（`seeded_env`） | **真实** |
| **控制面数据池 (`YamlFileHubRepository`)** | 真实（自定义异构域 YAML） | **真实** | **真实**（`seeded_env`） | **真实** |
| **运行时存储 & Checkpoint (`oda_runtime.db`)** | 真实（`tmp_path`） | 真实 | **真实**（含跨进程实例重启） | **真实** |
| **混合检索 (`HybridRrfRetriever`)** | 真实 | **真实** | **真实** | **真实** |
| **LLM (`tier_fast` / `tier_sql` / `tier_reasoning`)** | **`SpyChatModel` / `_SeqSpy`**（断言 Prompt 内容与路由分支） | 无 | 确定性编译轨 + `SpyChatModel` 注入验证 | **真实远程模型（Gemini 等）** |
| **外部系统（BI / MySQL 源库 / Ingestion）** | Mock Adapter | Mock Adapter（验 SPI 契约） | Mock Adapter | Mock Adapter |

---

## 二、Mock / Spy 的正确用法

1. **必须用 `SpyChatModel` / `_SeqSpy` 验证 LLM 契约，不能只测 `chat_model=None`**
   - 仅在 `chat_model=None` 下跑通集成测试，只能证明「确定性回退路径」没崩，**无法证明 Prompt 模板占位符正确、无法证明 `tier_fast` JSON 解析正确、无法证明 `CANNOT_ANSWER:` 拦截生效**。
   - 正确做法：注入 `SpyChatModel` 记录实际发送的 `messages`，同时断言：
     - **上游注入**：Prompt 里确实包含了目标表、血缘、会话历史，且**绝不包含**黑名单表（如 `ods_raw`）或敏感列；
     - **下游分支**：返回不同结果（正常 SQL / `CANNOT_ANSWER:` / `meta_qa` / 畸形输出）时，图确实走向对应节点。
2. **Mock Adapter 必须过 L2 契约测试**
   - `MockBIAdapter`、`MockIngestionAdapter`、`MockMySqlCatalogAdapter` 必须遵循 `oda_core.ports` 的 `Protocol` 签名并在 `tests/contract/` 验证，不允许在测试用例里随手写一个与 `Protocol` 脱节的匿名假对象冒充正式适配器。
3. **测试隔离与提速（`conftest.py`）**
   - 集成测试统一使用 `tests/integration/conftest.py` 的 `seeded_env`（单次 `pytest` 会话级本地只读模板 + 每用例独立克隆至 `tmp_path`），兼顾 10x I/O 提速与用例间零写污染。

---

## 三、五条不可逾越的测试红线

1. **禁止写「源码字符串 grep 假门禁」**
   - 反例：`assert "IntentType.META_QA" in graph_src`（写一句注释就能骗过）。
   - 正例：实例化真实 `OpenDataAgentGraph` 验证行为路由与编译图节点，AST 门禁只用于真正的结构红线（包依赖隔离、禁物理删除路由）。
2. **禁止「只断言 `status == "completed"`」的浅断言**
   - 数据查询用例必须同时断言：**精确节点轨迹（`execution_trace`）**、**实际返回数值真值**（如 7 天 `SUM(dau)`）及持久化副作用（如 JSONL 无重复、SQLite 无明文密码残留）。
3. **禁止用「硬编码 Demo 黑名单」代替「跨行业泛化验证」**
   - 要证明编排内核不绑定电商 Demo，直接在 `tmp_path` 构造一套完全异构的行业数据池（如物流域 `ads_freight_shipment_d` + `vault_pii.*`）端到端跑通 `DATA_QUERY` / `META_QA` / 黑名单拦截。
4. **禁止用 `tmp_path` 测试替代真实 CLI/HTTP 入口冒烟**
   - 改动 `scripts/oda_cli.py` 或 `app.py` 后，必须实际运行一次真实入口命令（避免再次漏掉 UNC 文件锁、重复日志或漏打 Trace）。
5. **改动任意 `prompts/*.md` 后必须跑 L4 对抗评测集**
   - `tests/evals/run_live_eval.py` 包含 4 类对抗用例（`E9` 目录外业务概念防静默造假、`E10` 是非/字段定位 `META_QA`、`E11` 跨话题防上下文污染、`E12` 未实现能力边界），改 Prompt 后必须用真实模型跑通，不能只靠 Mock 宣称有效。
