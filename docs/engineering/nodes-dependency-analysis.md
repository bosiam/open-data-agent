# LangGraph 15 节点依赖、状态读写与测试难度矩阵

> **用途**：精确记录 `packages/oda-agent/src/oda_agent/`（装配壳 `graph.py` + `nodes/*` + `state.py` + `routing.py` + `offline_fallback.py`）中全部 **15 个图节点** 与 `AgentState` 的读写契约、外部 Port/LLM/Prompt 依赖及测试策略，用于防止「上游写了字段、下游未消费」的生产-消费断链，并指导新增节点与重构。
> **同步基线**：`OpenDataAgentGraph._build_graph()`（15 节点、7 处条件边、统一 `_wrap_node` 轨迹包装）。

---

## 一、15 节点总览与依赖矩阵

| # | 节点名 | 所属文件 | 所属通道 | LLM Tier / Prompt | 外部 Port / 持久化依赖 | `interrupt()` | 测试难度 |
|---|---|---|---|---|---|---|---|
| 1 | `intake` | `nodes/intake.py` | 公共入口 | `tier_fast` / `intent_classify.md`（离线回退 `offline_fallback.py`） | `skill_registry`, `runtime_store` (audit) | 否 | 中（需测脱敏 + `SpyChatModel` JSON） |
| 2 | `deliver_chitchat` | `nodes/intake.py` | Lane 0 | `tier_fast` / `chitchat.md`（离线回退静态） | `runtime_store` (`get_recent_turn_summaries`) | 否 | 低（`SpyChatModel` 验历史注入） |
| 3 | `query_enhance` | `nodes/intake.py` | 公共主干 | `tier_fast` / `query_enhance.md`（离线回退枚举替换） | `runtime_store`, `hub_client`（仅离线枚举兜底） | 否 | 中（需测新话题禁污染 + 动态日期） |
| 4 | `clarify` | `nodes/intake.py` | 公共主干 | 无 | 无 | **是（同步追问）** | 中（需 `Command(resume=...)`） |
| 5 | `context_match` | `nodes/context_meta.py` | 公共主干 | 无（纯 Code） | `hub_client` (`list_blacklists`, `recall_context`), `runtime_store` (audit) | 否 | 中（需测黑名单/敏感列/血缘脱敏） |
| 6 | `deliver_meta_qa` | `nodes/context_meta.py` | Lane 1 | `tier_fast` / `meta_qa.md`（离线回退列表） | 无（纯消费 `recalled_*`） | 否 | 低（`SpyChatModel` 验无黑名单泄漏） |
| 7 | `complexity_check` | `nodes/complexity.py` | Lane 2/3 | 无（纯 Code） | `hub_client` (`list_data_sources`), `runtime_store` (audit), `ODA_DEFAULT_DATASOURCE` | 否 | 中（需测受限源/防重任务/默认方言） |
| 8 | `compile_or_draft` | `nodes/compile_draft.py` | Lane 2/3 | `tier_sql` / `sql_generate.md`（离线回退 `compiler.py`） | `hub_client`, `bi_port`, `ingestion_port`, `catalog_port`, `skill_registry` | **条件触发** (`bind_datasource`) | **高**（分支最多，含 `CANNOT_ANSWER:` 与 staged） |
| 9 | `guardrails` | `nodes/guardrails.py` | Lane 2/3 | 无（纯 Code） | `hub_client` (`list_blacklists`), `SqlglotValidator`, `query_port.supported_dialects`, `runtime_store` | 否 | 中（AST 禁删/黑名单/敏感列/方言兼容） |
| 10 | `deliver_sql_only` | `nodes/delivery_release.py` | Lane 2 | 无（纯 Code） | 无（保证 0 次 DB 执行） | 否 | 低 |
| 11 | `execute_and_deliver` | `nodes/delivery_release.py` | Lane 2/3 | `tier_sql`（报错自愈 1 次）+ `tier_reasoning` / `answer_synthesize.md` | `query_port`, `bi_port`, `SqlglotValidator` | 否 | **高**（真 SQLite 执行 + 报错自愈 + ECharts） |
| 12 | `release_gate` | `nodes/delivery_release.py` | Lane 3 | 无（纯 Code） | `hub_client` (`submit_release_bundle`), `runtime_store` (badcase) | **是（异步审批）** | **高**（跨重启恢复 + 驳回上限 + SoD） |
| 13 | `atomic_commit` | `nodes/delivery_release.py` | Lane 3 | 无（纯 Code） | `hub_client` (`promote_metric_draft`, `upsert_*`, `upsert_job`, `upsert_lineage`), `bi_port`, `ingestion_port` | 否 | **高**（验证持久化副作用与下一轮召回） |
| 14 | `blocked_refusal` | `nodes/delivery_release.py` | 横切阻断 | 无（纯 Code） | 无（保证 0 次 DB 执行） | 否 | 低 |
| 15 | `archive_memory` | `nodes/delivery_release.py` | 公共出口 | 无（纯 Code） | `runtime_store` (`append_message`, `save_turn_summary`) | 否 | 中（需验证无明文密码落库） |

> 注：所有 15 个节点均由 `_wrap_node()` 统一包装，额外写入 `execution_trace`（`operator.add` 累加）并调用 `tracing_adapter.record_step()`。

---

## 二、节点级 `AgentState` 读写契约表

| 节点 | 读取的关键 `AgentState` Keys | 写入的 `AgentState` Keys | 出口条件边与去向 |
|---|---|---|---|
| `intake` | `raw_query`, `user_role`, `sql_only`, `approval_mode`, `trace_id`, `task_id`, `revision_count` | `trace_id`, `task_id`, `raw_query`(脱敏), `intent`, `sql_only`, `inline_chart`, `chart_type`, `approval_mode`, `matched_skills`, `allowed_tool_groups`, `revision_count`, `blocked_reason`, `sop_path`, `status` | `_route_after_intake`: `blocked` → `blocked_refusal`；`chitchat`/`anomaly_diagnosis` → `deliver_chitchat`；否则 → `query_enhance` |
| `deliver_chitchat` | `session_id`, `raw_query`, `intent` | `sop_path`, `deliverable_status`, `status`, `final_answer` | 固定 → `archive_memory` |
| `query_enhance` | `session_id`, `raw_query`, `intent`, `user_role` | `canonical_query`, `requested_time_range_days`, `blocked_reason`(若超全局天花板) | `_route_after_enhance`: `blocked` → `blocked_refusal`；歧义复购/留存且无偏好/窗口 → `clarify`；否则 → `context_match` |
| `clarify` | `canonical_query`, `user_id` | `clarified_details`, `canonical_query` | 固定 → `context_match` |
| `context_match` | `canonical_query`, `intent`, `session_id`, `user_id` | `recalled_metrics`, `recalled_tables`, `recalled_lineage`, `recalled_jobs`, `recalled_dashboards`, `recalled_data_sources`, `domain`, `blocked_reason`, `sop_path`, `status` | `_route_after_match`: `blocked` → `blocked_refusal`；`intent == meta_qa` → `deliver_meta_qa`；否则 → `complexity_check` |
| `deliver_meta_qa` | `canonical_query`, `raw_query`, `recalled_*` | `sop_path`, `deliverable_status`, `status`, `final_answer` | 固定 → `archive_memory` |
| `complexity_check` | `canonical_query`, `intent`, `recalled_metrics`, `recalled_tables`, `recalled_jobs`, `approval_mode`, `requested_time_range_days`, `user_role`, `domain` | `sop_path`, `target_dialect`, `effective_policy`, `stage_queue`, `current_stage`, `matched_existing_job`, `blocked_reason`, `status` | `_route_after_complexity`: `blocked` → `blocked_refusal`；否则 → `compile_or_draft` |
| `compile_or_draft` | `canonical_query`, `sop_path`, `intent`, `recalled_*`, `target_dialect`, `matched_skills`, `approval_mode`, `current_stage`, `revision_feedback`, `sql_only` | `draft_metric_path`, `draft_sql`, `draft_ddl`, `bi_draft`, `ingestion_payload`, `soft_guidance`, `blocked_reason`, `sop_path`, `status` | 固定 → `guardrails` |
| `guardrails` | `blocked_reason`, `draft_sql`, `draft_ddl`, `target_dialect`, `recalled_tables`, `effective_policy`, `guardrail_retry_count`, `approval_mode`, `current_stage` | `draft_sql`(normalized), `policy_warnings`, `guardrail_retry_count`, `guardrail_retry_pending`, `revision_feedback`, `blocked_reason`, `sop_path`, `status` | `_route_after_guardrails`: `blocked` → `blocked_refusal`；`retry` → `compile_or_draft`（上限 1 次）；`sql_only` 或方言不兼容 → `deliver_sql_only`；Path B/C → `release_gate`；否则 → `execute_and_deliver` |
| `deliver_sql_only` | `draft_ddl`, `draft_sql`, `target_dialect` | `deliverable_status`, `status`, `final_answer` | 固定 → `archive_memory` |
| `execute_and_deliver` | `raw_query`, `canonical_query`, `draft_sql`, `target_dialect`, `intent`, `inline_chart`, `chart_type`, `committed_stages`, `bi_draft`, `soft_guidance` | `draft_sql`(若自愈), `query_result`, `chart_spec`, `bi_draft`, `deliverable_status`, `status`, `final_answer` | 固定 → `archive_memory` |
| `release_gate` | `task_id`, `thread_id`, `domain`, `user_id`, `current_stage`, `draft_*`, `bi_draft`, `ingestion_payload`, `revision_count` | `bundle_id`, `revision_feedback`, `revision_count`, `status`, `deliverable_status`, `final_answer` | `_route_after_release_gate`: `approve` → `atomic_commit`；`reject`（未超上限）→ `compile_or_draft`；`cancel`/超上限 → `archive_memory` |
| `atomic_commit` | `bundle_id`, `current_stage`, `stage_queue`, `committed_stages`, `approval_mode`, `draft_metric_path`, `bi_draft`, `ingestion_payload` | `bi_draft`, `committed_stages`, `current_stage`, `stage_queue`, `revision_feedback`, `deliverable_status`, `status`, `final_answer` | `_route_after_commit`: 还有 `current_stage` → `compile_or_draft`；需衔接出数 → `execute_and_deliver`；否则 → `archive_memory` |
| `blocked_refusal` | `blocked_reason` | `status`, `deliverable_status`, `final_answer` | 固定 → `archive_memory` |
| `archive_memory` | `session_id`, `user_id`, `raw_query`, `canonical_query`, `final_answer`, `sop_path`, `query_result` | `{}`（仅写 SQLite 持久化副作用） | 固定 → `END` |

---

## 三、已知生产-消费关键不变量（新增字段必查）

1. **安全脱敏不变量**：`intake` 拦截明文密码时必须原地覆写 `raw_query`，防止 `archive_memory` 把原始密钥写入 `task_messages`。
2. **拒绝静默降级不变量**：`compile_or_draft` 收到 `CANNOT_ANSWER:` 时必须写入 `blocked_reason` 并跳过 `compile_metric_sql`，严禁回退全表查数。
3. **跨阶段覆盖防护**：`atomic_commit` 提交 `bi` 阶段后写入 `committed_stages`，`execute_and_deliver` 必须检查 `"bi" in committed_stages`，禁止二次生成草稿覆盖已发布看板。
4. **方言与引擎对齐**：`complexity_check` 确定的 `target_dialect` 若不在 `query_port.supported_dialects` 内，`guardrails` 必须路由至 `deliver_sql_only`。
