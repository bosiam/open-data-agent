# Harness Engineering Changelog & Lessons Learned

> **目的**：沉淀每次实现/实测中踩过的坑以及开发规范、Lint、测试矩阵的演进历史。
> **铁律（`@poteto` 金字塔原则）**：每条踩坑必须明确写出**“下沉到了哪一层机器约束（API 防呆 / Lint / AST 架构测试 / CI / 评测集）”**，绝不只停留在口头提醒。

---

## 一、踩坑与根因下沉表（Lessons Learned → Pyramid Level）

| 日期 / 阶段 | 遇到的问题 | 根因分析 | 下沉到的机器约束层 |
|---|---|---|---|
| 2026-12-04 / M0 | 初始文档遗留 `tenant_id`、5 角色 RBAC、旧框架名与死链 | 方案演进过程中多篇文档未同步清理 | **L1/CI 文档grep巡检** + 明确垂直单组织边界写入 [01-architecture-overview.md](../01-architecture-overview.md) |
| 2026-12-04 / M1 | Windows 录制 GIF 时 `tempfile.TemporaryDirectory()` 清理 `demo_warehouse.db` 报 `[WinError 32]` | Python `sqlite3.connect()` 上下文只提交事务不立即释放文件句柄，Windows 锁文件导致清理失败 | **代码规范**：临时目录清理显式传 `ignore_cleanup_errors=True`（或显式 `conn.close()`） |
| 2026-12-04 / M1 | L4 真实 Gemini 实测首次跑出 4/8，OpenAI 兼容接口返回 `404` | Google 对新 Key 下线了 `gemini-2.5-flash`，且 `_generate_sql_with_llm` 捕获异常后静默回退掩盖了报错 | **API 防呆 + L4 门禁**：① 默认模型升级为 `gemini-3.5-flash-lite` 并支持 `GEMINI_MODEL` 环境变量覆写；② L4 真实模型评测必须作为发布前必跑项，禁止仅靠 Mock 测试宣布 LLM 链路可用 |
| 2026-12-04 / M1 | Windows 主机直接对 `\\wsl.localhost\...` UNC 路径跑 `ruff` 写 `.ruff_cache` 报 `os error 65` | 沙箱内跨 WSL 网络文件系统写缓存被拒 | **执行环境约定**：Windows 宿主机调用 `ruff` 传 `--no-cache`，或直接在 WSL 内执行 |
| 2026-12-06 / Harness v1 | 架构红线（`oda-agent` 禁导入 `oda_hub`、禁止物理 `DELETE`）仅写在文档里，CI 无法拦截 | 停留在金字塔最弱层（纯文本规则） | **二层静态门禁**：新增 [test_architecture_boundaries.py](../../tests/unit/test_architecture_boundaries.py) AST 自动扫描进 CI |
| 2026-12-08 / Docs | 修改 `01` 架构边界后，`02~06` 仍残留旧接口名（`ComputePort`）、旧用例数（10/20）与历史辩解废话；GitHub Mermaid 渲染宽图被挤压成细长竖条 | 改单篇文档未联动巡检兄弟文档；Mermaid 跨平台渲染不可控 | **工作流升级 + 静态 SVG**：① 在 [AGENTS.md](../../AGENTS.md) / [AGENTS_zh.md](../../AGENTS_zh.md) 新增 **Cross-Doc & Bilingual Sync** 铁律；② 核心总架构图改用自包含矢量图 [architecture.svg](../assets/architecture.svg) |
| 2026-12-08 / M2-00 | 独立只读 Reviewer 审计 `M2-00` 抓出 3 处隐藏安全/校验漏洞：① 被拦截的明文密码仍会流入 `archive_memory` 写入 `task_messages`；② `bind_datasource` 恢复的 `secret_ref` 未校验 `env://` / `vault://` 前缀；③ `_node_guardrails` 未在运行时校验 `draft_ddl` | 自己写代码又自己写测试存在盲区（只断言了 `status`，未断言 DB 未落盘明文密码） | **代码防呆 + 负向测试**：① 拦截明文密码时同步脱敏 `raw_query` 并在测试断言 `task_messages` 零残留；② `secret_ref` 强校验 scheme；③ `_node_guardrails` 运行时同步校验 `draft_ddl` |

---

## 二、工作流与规范演进记录（Workflow Evolution Log）

### v0.2（2026-12-06）· AI-Native Zero-Code-Review Harness v1
- **融合来源**：xAI (`@poteto` / `pstack` 金字塔) + OpenAI (Codex Harness Engineering) + Anthropic (Claude Code & Long-Running Harnesses)。
- **Lint 规则升级**：`ruff` 从 `E, F, I, UP, B` 扩展为 `E, F, I, UP, B, S, SIM, PT, C901`（引入 Bandit 安全扫描、反面条代码与圈复杂度上限 `<= 12`）；`mypy` 启用 `check_untyped_defs` 与 `disallow_untyped_defs` 并接入 GitHub Actions CI。
- **架构边界自动化**：新增 AST 边界测试强制校验四包依赖红线与 No-Delete 路由禁令。
- **测试范围联动机制**：确立「新功能 × L1/L2/L3/L4 测试范围同步更新矩阵」并固化进根目录 `<100` 行 [AGENTS.md](../../AGENTS.md)。
- **跨会话交接与熔断**：引入 [features.json](../../features.json) 单切片进度表、2 次失败 `git reset --hard` 熔断法则，以及独立只读 Reviewer + Proof Bundle 交付契约。

### v0.1（2026-12-04）· M0/M1 基础 TDD 规范
- 建立 6 篇模块化设计文档 + 12 个 Golden Cases（L1/L2/L3 零 Token 测试 + L4 真实 Gemini 评测）+ 动态终端演示 GIF 录制脚本。

## 2026-12-08 · Purging Domain Literals & Externalizing Prompts (`M2-00d`)
- **Symptom / Pitfall**: M1 deterministic fallbacks hardcoded e-commerce demo literals (`华东/华北`, `ads_traffic_dau_d`, `dwd_trade_orders_d`, `ods_raw.`, inline `bl_ods`/`bl_phone`) and inline LLM prompt f-strings inside a 1,139-line `graph.py`.
- **Root Cause**: Test-fitting during M1 rapid prototyping + missing L1 AST check for domain leakage into the generic `oda-agent` kernel.
- **Pushed Down to Layer**: **L1 Unit AST Gate** (`test_oda_agent_contains_no_hardcoded_data_pool_business_literals` & `test_prompt_templates_exist_and_render_cleanly` in `tests/unit/test_architecture_boundaries.py`), plus extracting `compiler.py` and versioned `prompts/*.md` templates + dynamic `hub_client.list_blacklists()` + `SkillRegistryPort` wiring.
