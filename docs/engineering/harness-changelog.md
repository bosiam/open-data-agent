# 工程护栏演进日志与踩坑沉淀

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
| 2026-12-09 / 全路径监控与 CLI 入口 | ① Windows UNC 路径跑 `oda_cli.py chat` 报 SQLite `database is locked`；② 引入 `_wrap_node` 后残留旧 `self._trace` 导致 JSONL 每节点双份记录（一条 `0.0 ms` 空行）；③ `release_gate` 挂起与 `/approve` 恢复漏打 Trace；④ 新命令（`trace` / `/trace` / `--proxy`）未同步写入 `README.md` | 仅靠 `pytest tmp_path` 与 `python -c` 替代真实 CLI 冒烟；替代型重构未全局搜索清理旧打点；测试断言过宽（`count >= 8`）；将用户入口文档同步拖延到推送前 | **真实入口冒烟 + 严格轨迹断言 + `AGENTS` 第 9 条**：① `oda_cli.py` 新增 `_sqlite_dir()` 规避 UNC 9P 文件锁并统一 `_print_trace_summary` / `/trace`；② 清理全部节点内旧 `self._trace` 并在 [test_execution_path_tracing.py](../../tests/integration/test_execution_path_tracing.py) 锁死 JSONL 节点序列无重复且 `summary` 非空；③ 新增用户可见命令/端点当次同步双语 `README` |
| 2026-12-09 / 首轮基础意图与枚举覆盖 | ① `IntentType.META_QA` / `CHITCHAT` 已声明枚举却未接图路由，用户问「有哪些指标」「你好」掉进 `DATA_QUERY` 强跑 SQL；② 跨模块凭记忆猜字段/属性名（`table_name` / `role` / `_get_tier_model` / `prompt_loader`）引发 `AttributeError` 或展示 `None` | 以内部特定用例驱动而非真实用户首轮对话驱动；枚举声明与路由接线脱节无门禁；写代码前未核对 `models.py` 字段定义 | **L1 `IntentType` 覆盖门禁 + 8 条路径断言 + `AGENTS` 第 10 条**：① 新增 `test_all_active_intent_types_are_wired_in_graph` 强制校验所有活跃枚举必接线；② 新增 `deliver_chitchat`、`deliver_meta_qa` 与 `tier_fast` `prompts/intent_classify.md` 语义兜底；③ 补齐 8 条节点序列轨迹测试（含 `source_role` 非 `None` 断言） |
| 2026-12-09 / 文档排版与去 AI 味 | ① `README.md` 顶部 2 枚 `shields.io` 徽章在本地预览器被当原始 `<svg>` 文本渲染且竖向堆叠；② 文档混入「AI-Native」「11 张统一暗色 SVG」等 AI 味表述，且兄弟文档留存过时计数 | 未区分「面向人类读者的作品集文档」与「面向 AI 工具的协作约束」，未用 `<p><img>` 显式约束远程徽章渲染 | **文档规范（`AGENTS` 第 10 条）**：① 远程徽章统一单行 `<p><img .../></p>`；② 面向人类文档保持克制客观的工程表述，清理 AI 营销词与兄弟文档过时计数 |
| 2026-12-09 / WSL2 跨 9P I/O 与测试设计（通用） | ① Windows Python 跨 `\\wsl.localhost`（9P 协议）加载 `.venv` 与拷贝种子导致全量测试耗 `118s`、SQLite 报 `database is locked`；② 用例叠加冗余（7 条轨迹测试重复覆盖原场景），且存在源码字符串 grep 假门禁与硬编码 `ods_raw` 检查 | ① Windows 与 WSL2 跨 9P 协议高频小文件慢 10~50 倍且不完整支持 SQLite 文件锁；② 将行为契约退化为脆弱文本匹配，未把新断言合入既有场景 | **环境同盘 + 行为门禁重构**：① WSL 原生盘使用 `UV_PROJECT_ENVIRONMENT=.venv-wsl`（`.gitignore` 忽略），全量测试 `118.17s → 12.84s`（**9.2x**）；② `tests/integration/conftest.py` 用 `scope="session"` 只读模板 + 每用例克隆（`125.7ms → 12.2ms`，无跨次缓存过期）；③ 删除源码字符串门禁，改为真实 `IntentType` 行为测试、`SpyChatModel` `tier_fast` 闭环与非电商（物流域）跨行业泛化测试，并将 7 条轨迹断言并入原集成测试（`70 → 64` 零冗余） |
| 2026-12-09 / LLM 静默口径造假（`BC-05`，通用） | 提问目录外业务概念（「昨天有多少外卖订单」）时，LLM 静默丢弃「外卖」条件查全量电商订单，`answer_synthesize` 又按原问句背书「外卖订单 0 单」；且 `query_enhance` 缺新话题禁继承约束、`anomaly_diagnosis` 静默回落 `data_query`、`reference_date` 启动固化 | Prompt 只写 Happy Path 强迫输出合法格式，未设计合法退出通道（Escape Hatch）；下游总结盲信上游 SQL 口径；评测集缺少 Out-of-Schema 对抗用例 | **4 节点防幻觉契约 + `AGENTS` 第 11 条**：① `sql_generate.md` 新增 `CANNOT_ANSWER:` 显式拒答出口并在 `graph.py` 直接阻断（不回退全表编译、0 查库）；② `answer_synthesize.md` 强制只陈述 `Executed SQL` 实际口径；③ `query_enhance.md` 禁新话题继承历史条件且 `reference_date` 动态取当天；④ `anomaly_diagnosis` 给明确 v0.3 提示；⑤ 新增 `SpyChatModel` 行为回归测试并记录 `BC-05` |
| 2026-12-09 / 告别规则打地鼠（通用） | 问「现在有没有外卖订单表」时 `deliver_meta_qa` 未回答「没有」而是直接甩出全部 3 张表；此前仅靠人工逐句试出问题再打单点 `if` 补丁 | ① 用固定 `if/else` 模板硬接开放式自然语言问答，表达方式无穷无尽必然漏判；② L4 评测集缺少按失败类型组织的对抗场景矩阵 | **安全取数与接地问答分层 + L4 对抗矩阵（`AGENTS` 第 12 条）**：① 代码层只负责脱敏取数，开放式元数据问答交由 `tier_fast` + `prompts/meta_qa.md` 接地回答（离线回退确定性列表），一次性通吃是非/字段定位/对比/盘点；② [run_live_eval.py](../../tests/evals/run_live_eval.py) 扩充至 12 项（新增 `E9`~`E12` 四类对抗用例：Out-of-Schema 拒答、存在性/字段定位 META_QA、跨话题防上下文污染、未实现能力边界） |

---

## 二、工作流与规范演进记录

### v0.4（2026-12-09）· 全路径监控、四大执行通道与真实入口门禁
- **全路径监控与可观测边界**：新增 `TracingPort` + `_wrap_node` 统一节点打点、`GET /api/admin/traces`、CLI `trace` 子命令与交互内 `/trace` 人类可读时间线，明确图内轨迹与外部 **Langfuse** 的职责边界。
- **四大执行通道收敛**：补齐 `Lane 0 (CHITCHAT)` 与 `Lane 1 (META_QA)` 直出路径 + `tier_fast` `prompts/intent_classify.md` 语义兜底，新增 L1 `IntentType` 路由覆盖门禁与 8 条精确节点序列轨迹测试（全量 70/70 通过）。
- **规范下沉**：`AGENTS` 增补第 9 条（真实入口冒烟 + 替代重构清理 + 用户文档当次同步）与第 10 条（先核对模型字段再编码 + 人类文档去 AI 味）。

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
