# AI-Native 工程护栏演进日志与踩坑沉淀

> **目的**：沉淀每次实现/实测中踩过的坑，以及开发规范、Lint、测试矩阵与评测体系的演进历史。
> **铁律（`@poteto` 金字塔原则）**：每条踩坑必须明确写出**“下沉到了哪一层机器约束（API 防呆 / Lint / AST 架构测试 / CI / 评测集）”**，绝不只停留在口头提醒。

---

## 一、踩坑与根因下沉表（Lessons Learned → 金字塔下沉层）

| 日期 / 阶段 | 遇到的问题 | 根因分析 | 下沉到的机器约束层 |
|---|---|---|---|
| 2026-12-04 / M0 | 初始文档遗留 `tenant_id`、5 角色 RBAC、旧框架名与死链 | 方案演进过程中多篇文档未同步清理 | **L1/CI 文档巡检** + 明确单组织边界写入 [01-architecture-overview.md](../01-architecture-overview.md) |
| 2026-12-04 / M1 | Windows 录制 GIF 时 `tempfile.TemporaryDirectory()` 清理 `demo_warehouse.db` 报 `[WinError 32]` | Python `sqlite3.connect()` 上下文只提交事务不立即释放文件句柄，Windows 锁文件导致清理失败 | **代码规范**：临时目录清理显式传 `ignore_cleanup_errors=True`（或显式 `conn.close()`） |
| 2026-12-04 / M1 | L4 真实 Gemini 实测首次跑出 4/8，OpenAI 兼容接口返回 `404` | Google 对新 Key 下线了 `gemini-2.5-flash`，且 `_generate_sql_with_llm` 捕获异常后静默回退掩盖了报错 | **API 防呆 + L4 门禁**：① 默认模型升级为 `gemini-3.5-flash-lite` 并支持 `GEMINI_MODEL` 环境变量覆写；② L4 真实模型评测作为发布前必跑项，禁止仅靠 Mock 宣布 LLM 链路可用 |
| 2026-12-04 / M1 | Windows 宿主机对 `\\wsl.localhost\...` UNC 路径跑 `ruff` 写 `.ruff_cache` 报 `os error 65` | 沙箱内跨 WSL 网络文件系统写缓存被拒 | **执行环境约定**：Windows 宿主机调用 `ruff` 传 `--no-cache`、`mypy` 传 `--no-incremental --cache-dir=nul`，或直接在 WSL 内执行 |
| 2026-12-06 / Harness v1 | 架构红线（`oda-agent` 禁导入 `oda_hub`、禁止物理 `DELETE`）仅写在文档里，CI 无法拦截 | 停留在金字塔最弱层（纯文本规则） | **L1 静态 AST 门禁**：新增 [test_architecture_boundaries.py](../../tests/unit/test_architecture_boundaries.py) 自动扫描进 CI |
| 2026-12-08 / Docs | 修改 `01` 架构边界后，`02~06` 仍残留旧接口名与旧用例数；GitHub Mermaid 宽图渲染被挤压错位 | 改单篇文档未联动巡检兄弟文档；Mermaid 跨平台中文排版不可控 | **工作流升级 + 统一暗色 SVG**：① 在 [AGENTS_zh.md](../../AGENTS_zh.md) / [AGENTS.md](../../AGENTS.md) 新增**跨文档与中英文自动同步**铁律；② 全仓库 Mermaid 清零，统一为 11 张暗色 SVG |
| 2026-12-08 / M2-00 | 独立只读 Reviewer 抓出 3 处隐藏安全漏洞：① 被拦截的明文密码仍流入 `archive_memory` 落盘 `task_messages`；② `bind_datasource` 恢复的 `secret_ref` 未校验 `env://` / `vault://`；③ `_node_guardrails` 未校验 `draft_ddl` | 自己写代码又自己写测试存在盲区（只断言了 `status`，未断言 DB 零明文残留） | **代码防呆 + 负向回归测试**：① 拦截明文密码时同步脱敏 `raw_query` 并断言 `task_messages` 零残留；② `secret_ref` 强校验前缀；③ `_node_guardrails` 同步校验 `draft_ddl` |
| 2026-12-08 / M2-00b | 独立只读 Reviewer 抓出 4 处状态机边界缺陷：① 空 SQL 豁免放宽到全路径；② Stage 3 BI 审批发布后衔接 `execute_and_deliver` 被二次草稿覆盖；③ Path B 提前返回漏初始化 `stage_queue`；④ 多阶段挂起时 `decide_release` 返回陈旧 `completed` | 新增分阶段循环时未同步收紧跨阶段边界与网关响应态 | **状态机护栏 + 回归用例**：① 仅 `staged + metric` 豁免空 SQL；② 检查 `committed_stages` 防止覆盖已发布 BI；③ 统一 `_attach_staged_queue()`；④ `decide_release` 优先判断 `__interrupt__` 返回 `awaiting_input` |
| 2026-12-08 / M2-00d | `graph.py` 膨胀至 1,139 行，且 M1 确定性兜底里硬编码了电商 Demo 常量（`华东/华北`、`ads_traffic_dau_d`、`dwd_trade_orders_d`、`ods_raw.`、`bl_ods`）与内联 LLM Prompt 字符串 | M1 快速过测时“面向测试硬编码” + 缺少内核去业务化 AST 检查 | **L1 反硬编码 AST 门禁 + 模块拆分**：① 新增 `test_oda_agent_contains_no_hardcoded_data_pool_business_literals` 自动扫描 `data_pool/` 常量防泄漏；② 抽离纯元数据驱动的 [compiler.py](../../packages/oda-agent/src/oda_agent/compiler.py) 与版本化 [prompts/*.md](../../packages/oda-agent/src/oda_agent/prompts/sql_generate.md)；③ 动态读取 `hub_client.list_blacklists()` 与 `SkillRegistryPort` |
| 2026-12-08 / 全仓闭环审计 | 逐行复盘发现 8 处生产-消费断链：① 新指标审批未落盘 `metrics.yaml`；② 驳回无终止边/上限；③ OLTP 保护靠中文字符串而非 `allow_direct_query`；④ `complexity_check` 未读 `recalled_jobs` 防重；⑤ 召回未剔除敏感列与样本字段；⑥ 中文查表靠 `<=5` 兜底掩盖 `split()` 失效；⑦ 执行写死 `sqlite`；⑧ `oda_cli` 遇 `bind_datasource` 崩溃 | 单端测试未覆盖“写入→消费→下一轮持久化副作用”；小规模 Demo 数据与 `chat_model=None` 掩盖了检索和 Prompt 断链 | **规范与测试闭环升级**：① [AGENTS.md](../../AGENTS.md) / [AGENTS_zh.md](../../AGENTS_zh.md) 新增第 7 条「生产→消费→副作用闭环与五端巡检」；② 新增 [test_closure_and_safety_fixes.py](../../tests/integration/test_closure_and_safety_fixes.py)（含 >6 表去兜底中文召回、下一轮新指标召回、重复任务拦截、敏感列剔除、驳回终止与方言透传） |
| 2026-12-08 / 混合检索与路由 | ① 接入内存向量后，哈希碰撞多召回 1 张噪音表导致 `all(not allow_direct_query)` 放过 OLTP 拦截；② `sql_only` 排在 `release_gate` 后导致 Spark/Flink/Hive 纯出 SQL 被误挂审批；③ `jobs.yaml` 与 `lineage.yaml` 双写且 Prompt 重复注入；④ 文档未显式区分“已实现”与“规划中” | 模糊检索带噪与 `all()` 逻辑冲突；路由未按副作用风险排序；多表同一事实双写 | **底层护栏 + 架构收敛**：① `InMemoryVectorIndex` 设 `min_score=0.15` + 精确表名优先，安全层改为按主目标表 `tables[0]` 拦截；② 路由顺序固化为 `blocked > sql_only > release_gate > execute`；③ `jobs.yaml` 与 `lineage.yaml` 存储分离、读时投影合一注入 `{lineage_desc}`；④ `03` 节点说明书新增「实现状态」列；⑤ `AGENTS` 新增第 8 条「本地 Review 先行，禁止自动 push」 |

---

## 二、工作流与规范演进记录

### v0.3（2026-12-08）· 内核去业务化、Prompt 外置与量化评测闭环
- **量化评测与 Badcase 闭环**：新增 [run_quant_eval.py](../../tests/evals/run_quant_eval.py) 与 [eval-report.md](eval-report.md)，量化追踪 `Context Recall@K`、SQL/路由准确率、护栏拦截率与 Skill 路由准确率（15/15 = 100%）。
- **领域资产与 AI CLI 互通**：沉淀 2 个可复用数据领域 `SKILL.md`（SQL 质量审查、BI/数仓口径对账）并新增轻量 stdio [oda_mcp_server.py](../../scripts/oda_mcp_server.py)。
- **内核洁癖门禁**：新增 L1 AST 反硬编码守卫与 Prompt 模板渲染单测，彻底杜绝 Demo 业务常量混入通用内核。

### v0.2（2026-12-06）· AI-Native 零人工 Review 护栏体系 v1
- **融合来源**：xAI（`@poteto` / `pstack` 验证金字塔）+ OpenAI（Codex Harness Engineering）+ Anthropic（Claude Code & 长程任务护栏）。
- **Lint 规则升级**：`ruff` 启用 `E, F, I, UP, B, S, SIM, PT, C901`（含 Bandit 安全扫描与圈复杂度上限 `<= 12`）；`mypy` 启用严格类型检查并接入 GitHub Actions CI。
- **架构边界自动化**：新增 AST 边界测试强制校验四包依赖红线与禁止物理删除路由禁令。
- **跨会话交接与熔断**：引入 [features.json](../../features.json) 单切片进度表、2 次失败 `git reset --hard` 熔断法则，以及独立只读 Reviewer + Proof Bundle 交付契约。

### v0.1（2026-12-04）· M0/M1 基础 TDD 规范
- 建立 6 篇模块化设计文档 + 12 个黄金验收用例（L1/L2/L3 零 Token 测试 + L4 真实 Gemini 评测）+ 终端演示 GIF 录制脚本。
