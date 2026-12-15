# 第 1 轮审稿报告 — Doubao（初审）

- **裁决结果（Verdict）**: `CHANGES_REQUESTED`
- **阻断项数量**: 8

## 总结

v1.1 确实把上一轮 9 项问题的文字面都补上了：27 处计数与 C 类 8 处已改对，ColumnDef/CTAS 双扫、allowed_statements、HubClient.list_metrics、table_create 全程 draft_sql 为空、guardrails 三通道矩阵、4 个测试文件的迁移清单、{{ }} 转义也都落到章节里，方向正确、可执行性明显提升。但仍存在 8 项真实缺陷，其中 2 项属安全与失败路径的硬伤：一是 §3.1 声称真白名单，却又说统一复用 DESTRUCTIVE_EXPRESSIONS 常量，实测 ALTER ADD COLUMN、RENAME、OPTIMIZE（sqlglot 降级为 exp.Command）、以及 allow_ddl=True 下的 CREATE VIEW 全部放行，AM-02 即使全绿也守不住仅放行单条 CREATE TABLE；二是 promote_metric_draft 改为抛 ValueError 后没有定义 atomic_commit 的异常处置，现有 _wrap_node 会原样 re-raise，结果是整轮 invoke 抛异常、无审计、无用户回执、ReleaseBundle 永停 pending，且先落盘再更新 bundle 的重放在 insert-only 下不幂等。另外三处属契约缺失：guardrails 通道 3 没有定义如何取得草稿内容（SPI 只新增了 list_metrics），审批人域实际由 approval_mode 决定而 AM-09/AM-13 无条件断言 metric_owner 与 data_eng_owner，target_dialect 四个来源的优先级未定义且 _EXPLICIT_DIALECT_RE 还有第三处使用点（graph.py:698）未列入处置。这些都能在 spec 层拍板，不需要业务方介入，故裁决为 CHANGES_REQUESTED 而非 NEEDS_HUMAN_CLARIFICATION。

## 阻断项（Blocking Issues）

- **[D-01] (critical, §3.1 / §3.3 通道 2)**: 白名单语义与实现机制自相矛盾，且实测守不住。§3.1 要求仅放行 exp.Create 且 kind 为 TABLE、其余 UPDATE/INSERT/MERGE/DROP/DELETE/TRUNCATE/ALTER 一律拒绝，但同段又说统一复用 DESTRUCTIVE_EXPRESSIONS 常量以消除重复 if/elif——该常量只有 Drop、Delete、TruncateTable、Update、Insert，是黑名单而非白名单。实测结果：ALTER TABLE t ADD COLUMN x String 在 allow_ddl=False 与 True 下均 is_valid=True 且零 violation；RENAME TABLE 与 OPTIMIZE TABLE 被 sqlglot 降级为 exp.Command，同样零 violation；CREATE VIEW 在 allow_ddl=True 下也放行。这意味着 AM-02 之外的表结构变更语句全部漏过，与 §1 非目标不开放 ALTER 直接冲突。另外单条约束未写、CTAS 归属未定：实测 CREATE TABLE a.c AS SELECT phone FROM a.t 的 kind 同样是 TABLE、expression 为 Select，仅凭 kind 无法区分显式列定义 DDL 与 CTAS。
  - **修改建议**: 删除复用 DESTRUCTIVE_EXPRESSIONS 的实现指引，改为真白名单：解析后取每条 statement 的类型，不在 allowlist 内一律 READONLY_VIOLATION，解析降级为 exp.Command 的一律拒绝（不信任 fallback）；显式写明多语句一律拒绝；并明确 CTAS 是否属于 CREATE_TABLE（若 table_create 只做结构注册，建议允许列定义 DDL、拒绝含 Select 的 CTAS）；AM-02/AM-03 分别覆盖 ALTER ADD COLUMN、RENAME、Command 兜底三条否定用例。
- **[D-02] (critical, §1 非目标 / §3.2 / §4.1.7)**: 提交期失败语义只写了顺序写入与失败报错语义，实质未定义。promote_metric_draft 改为 insert-only 并抛 ValueError 后，atomic_commit 没有任何捕获分支，而 _wrap_node 捕获异常后只记 trace 就 re-raise（graph.py:454-467），后果是整轮 graph.invoke 抛出异常：用户拿不到回执、审计日志无记录、ReleaseBundle 停在 pending 成为孤儿单。此外先落盘目标资产再更新 ReleaseBundle 状态在进程中断后重放时并不幂等——insert-only 会让重放直接撞 DUPLICATE_METRIC_EXISTS 并再次抛异常；而流程中从未调用过 hub_client.decide_release，bundle 状态到底由谁翻成 approved 也没写。
  - **修改建议**: 补一节提交失败与重放语义：捕获 ValueError 与 IO 异常后写 audit(ATOMIC_COMMIT_FAILED)、status=failed、给出可读回执、bundle 置 rejected 或 rolled_back；给出幂等键与重放策略（已存在同内容草稿时视为成功而非冲突）；明确 bundle 状态迁移的责任方与调用点（decide_release 或 hub 侧），并把三种半成功状态（资产已写但 bundle 未更新、bundle 已更新但资产写失败）的处置列成表。
- **[D-03] (major, §3.1 / §3.3 通道 3)**: 指标表达式校验缺少数据载体，契约缺口导致 AM-11 无法实现。通道 3 的触发条件是 draft_metric_path 非空，校验对象是读取草稿 MetricSpec 的 expression_sql 与 filter_sql，但 §3.1 只给 HubClient 新增了 list_metrics，没有任何读取草稿内容的接口；upsert_metric_draft 返回的是 hub 侧 data_pool/drafts/ 下的文件路径，让 oda-agent 按路径直读属于跨层访问 hub 存储，并让 agent 承担 hub 的 YAML schema 解析职责，与既有控制面只走 HubClient 的分层约定相悖。
  - **修改建议**: 在 AgentState 增加 metric_draft 字典（由 compile_or_draft 回填，guardrails 直接消费内存态，写完草稿后无需回读文件）；或显式新增 HubClient.read_metric_draft(path) 返回 MetricSpec。二者择一写进 §3.1 的 SPI 清单，并说明通道 3 的输入来源，避免实现者自行按路径读文件。
- **[D-04] (major, §4.1.7 / §4.2.7 / AM-09 / AM-13)**: 审批人域断言与既有实现不匹配，验收不可复现。§4.1.7 与 §4.2.7 无条件写 release_gate 的 metric_owner 与 data_eng_owner，AM-09/AM-13 也按此断言；但审批人取自 _STAGE_APPROVER_MAP.get(stage, admin_owner)（graph.py:1716），而 bundled 模式（intake 默认值）current_stage 为空字符串，实际审批域是 admin_owner。spec 既未指定两条路径的 approval_mode，也未定义 TABLE_CREATE 的 stage_queue，导致同一份 AM 在 bundled 下必然红、在 staged 下才绿。
  - **修改建议**: 明确两条路径的默认 approval_mode（建议 staged，并说明 bundled 下审批域如何降级），把 approver 判定从空 stage 兜底 admin_owner 改为按 intent 加 stage 映射（METRIC_CREATE 到 metric_owner、TABLE_CREATE 与 PATH_B 到 data_eng_owner），并在 AM-09/AM-13 的输入里显式写上 approval_mode 与期望的 stage 及 approver_domain。
- **[D-05] (major, §2C 方言正则 / §4.2)**: 方言解析的处置不完整且优先级未定义。其一，_EXPLICIT_DIALECT_RE 在代码里有三处使用，spec 只列了 graph.py:75 与 1177，漏掉 graph.py:698（离线 _offline_classify_intent 的 ETL_OR_STREAM 判定，方言词加任务或作业），按现稿直接删常量会让该分支失去判据、离线 ETL 意图静默降级为 data_query，且 §5 迁移清单未覆盖相关用例。其二，intent_classify 新增 target_dialect 字段后方言来源变成四个（LLM 字段、mentioned_dialects、表级 engine_dialect、_resolve_default_dialect），spec 未给优先级；若 LLM 字段优先级高于表级方言，同一问句可能按错方言出 SQL，例如提到 ClickHouse 但召回的表在 sqlite 演示库。
  - **修改建议**: 把 graph.py:698 补进 §2C 的位置列并给出替代（迁入新意图回退词表，或随正则删除并列入 §5 迁移清单）；新增一张方言解析优先级表：显式 source_id 高于问句显式方言、高于召回表 engine_dialect、高于 is_default 或 OLAP 默认、最后失败；并声明 LLM 的 target_dialect 仅在用户显式指定库或方言时参与，不得覆盖已唯一确定的表级方言。
- **[D-06] (major, §3.3 Prompt / §3.3 通道 2)**: 新 Prompt 与 DDL 通道缺少失败回退与重试路径。metric_draft 与 ddl_generate 模板未定义 LLM 返回非 JSON、空串、带 Markdown 围栏、多语句或调用超时时的处置；既有 SQL 链路有异常兜底与 1 次 FEEDBACK_RETRY，而 DDL 校验失败时 guardrails 会把 retry_action 强制置 False（graph.py:1555-1556）直接 BLOCK，等于任何格式噪声都变成硬失败，AM-13 这类端到端正向用例会随模型输出抖动而红。
  - **修改建议**: 补一张 LLM 输出失败矩阵：JSON 解析失败时回落离线模板（metric_draft 用通用抽取、ddl_generate 用 draft_ddl_from_user_spec）或 1 次重试；DDL 违规接入 FEEDBACK_RETRY（上限 1 次，复用 guardrail_retry_count），超过上限再 BLOCK；写明 LLM 超时与异常时的降级行为与审计字段。
- **[D-07] (major, §2B 纪律与例外 / §2C 末行)**: 离线破坏性意图检测器机制未定义，且与自己的纪律条款冲突。§2C 要求离线若检测到破坏性或敏感导出意图则显式 BLOCKED(DESTRUCTIVE_INTENT_FORBIDDEN)，但没说检测载体是什么；§1B 的例外只授权为新增一级意图提供最小离线回退词表，并未覆盖这第三类词表或正则。同时 AM-05 的静态门禁是按具体变量名（_UNREGISTERED_RATE_RE 等）扫描，改个名字重新引入同类业务语义正则不会被拦，退场治理会留下可回潮的口子。
  - **修改建议**: 把离线词表统一抽象为一份数据驱动清单（如 intent_fallbacks.yaml，或模块级 FALLBACK_KEYWORDS 加 DESTRUCTIVE_INTENT_KEYWORDS），扩写 §1B 例外条款覆盖三类词表；AM-05 改为白名单式扫描，即 packages 内不允许出现清单外的 re.compile 业务语义正则，并在清单中显式登记新增的两组关键词。
- **[D-08] (major, §4.2 / AM-16)**: 验收断言二值不唯一，Red-First TDD 无法先写红。AM-16 预期为 BLOCKED(AMBIGUOUS_TARGET_SOURCE) 或 clarify，§4.2 同处也写或追问；两种结果对应完全不同的节点路径与状态（blocked_refusal 与 clarify 中断），测试无法同时断言，等于该条验收没有可验证标准。
  - **修改建议**: 单值化拆成两条：未指定目标库时必须 clarify（断言 interrupt 的 question）；同时提及多个 OLAP 源时必须 BLOCKED(AMBIGUOUS_TARGET_SOURCE)（断言 blocked_reason 与 0 审批单）。若确实想保留弹性，则改为断言不得进入 compile_or_draft 且 decision 落在 clarify 与 blocked 的集合内，并显式写出该集合。

## 非阻断建议（Non-Blocking Suggestions）

- AM-04 标为 L1 Unit，但三通道隔离需要构建 graph 与 state，建议改标 L3 或明确为节点级单测，避免层级标注与实际成本不符。
- allowed_statements 用 set 的字面量（如 CREATE_TABLE）容易散落拼写错误，建议改为 StrEnum 或模块级 frozenset 常量，并在 §3.1 列出全部合法取值。
- promote_metric_draft 的重复判定建议写成等值且大小写不敏感，并分别给出 metric_id、name、alias 三类冲突的报错文案；命中 aliases 这种表述容易被实现成子串匹配而过杀，例如新指标别名销售额撞到已有 name。
- §4.2 无 db 时 URN 回落为 dialect 加 ads 加 table 属隐式约定，建议改为必填或可配置，并说明与 blocked_table_patterns（如 ods_raw.*）的交互，避免隐式前缀把表落进被屏蔽命名空间。
- §6 声称 L1/L2/L3 均衡，建议补一张目录映射（unit、contract、integration）与 0-Token 全绿的 CI 命令，便于对照 docs/06 的验收口径复跑。
- §5 迁移表可补一行说明 test_state_machine_doc_sync.py 不受本 spec 影响（不新增图节点），但新增 IntentType 会牵动 README 与 docs 的意图清单，避免实施时误判文档无需同步。
