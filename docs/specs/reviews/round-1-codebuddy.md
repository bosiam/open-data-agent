# 第 1 轮审稿报告 — CodeBuddy（交叉复审）

- **裁决结果（Verdict）**: `CHANGES_REQUESTED`
- **阻断项数量**: 2

## 总结

v1.1 已将 27 处正则计数、C 类 8 处处置、ColumnDef/CTAS 双扫、allowed_statements、HubClient.list_metrics、三通道 guardrails 矩阵与 4 个测试迁移清单补齐，方向正确且可执行性明显提升。复核 Doubao 的 8 项阻断后，确认其中 2 项为安全/失败路径硬伤（D-01 白名单守不住、D-02 提交失败与重放语义缺失），另有多项契约/验收缺口成立，个别项（D-05、D-06）措辞偏重需以实际代码为准。独立盲区排查新增 2 项 Doubao 漏审问题：通道 2/3 未规定黑名单须与 governance_rules.yaml 派生规则合并，以及镜像注册“非覆盖”声称与 sync_physical_mirror 的 upsert 契约冲突。所有问题均可在 spec 层收敛，无需业务方拍板，故裁决 CHANGES_REQUESTED 而非 NEEDS_HUMAN_CLARIFICATION。全程严格只读，未修改任何文件。

## 阻断项（Blocking Issues）

- **[CB-01] (critical, §3.3 通道 2/3、§4.1.7、§4.2.7)**: 通道 2（DDL）与通道 3（指标表达式）直接调用 validator.validate_safe(draft_ddl/expr, dialect, blacklists, ...)，但全文未规定传入的 blacklists 从何而来、是否包含从 governance_rules.yaml 派生的 blocked_column_patterns（*.phone / *.id_card）。data_pool 中并不存在独立的 blacklists.yaml，敏感列黑名单的权威源是 governance_rules.yaml（global_security_redlines），而 derive_blacklist_rules() 是 policy 引擎内部投影。若实现者仅传 hub_client.list_blacklists() 或 state 中残留的旧黑名单，则建表 ColumnDef 与指标表达式将完全绕过治理规则中的敏感列拦截，导致 AM-03/AM-11 的敏感列断言失去权威数据源支撑，形成真实安全旁路。
  - **修改建议**: 在 §3.3 明确通道 2/3 的 blacklists 定义为 hub_client.list_blacklists() 与 derive_blacklist_rules(list_governance_rules()) 的并集（由 hub 侧统一暴露，避免 agent 直接解析治理 YAML），并在 AM-03、AM-11 各补一条用例，其敏感列仅由 governance_rules.yaml 声明而非 data_pool 其他来源，以证明派生黑名单确实生效。
- **[CB-02] (major, §4.2.7、§4.3 Producer→Consumer→Side-Effect 表)**: §4.3 将 atomic_commit 的副作用描述为“持久化写入 metrics.yaml / catalog_mirrors.yaml（insert-only / 非覆盖）”，但 §4.2.7 明确调用 hub_client.sync_physical_mirror()，而该 SPI 的既有契约是“Upsert physical mirror ONLY; never overwrite business overlay fields”——即对物理镜像本身是覆盖式写入，仅业务 overlay 字段受保护。因此同名 URN 重复建表会静默覆盖既有物理镜像的 columns / sample_rows / last_synced_at，与“非覆盖”及 insert-only 治理目标冲突，也可能污染已上线表的召回视图。
  - **修改建议**: 明确该副作用的准确语义为“仅 upsert 物理镜像、保留 business overlay”，不要笼统写“非覆盖”；并在 atomic_commit 注册镜像前按规范化 URN 做存在性检查：已存在则 BLOCKED(DUPLICATE_TABLE_EXISTS) 并写审计（与指标 insert-only 对齐），或显式声明允许覆盖并列出被覆盖字段与审计要求；同步在 AM-13 增加一条重复建表的负向断言。

## 对 Doubao 意见的复核

- **D-01** -> `PARTIAL`: 安全结论成立：security.py 中 DESTRUCTIVE_EXPRESSIONS 仅含 Drop/Delete/TruncateTable/Update/Insert，_check_statement_safety 只对含 DROP 的 exp.Alter 与 !allow_ddl 下的 exp.Create 报错，因此 ALTER ... ADD COLUMN、allow_ddl=True 下的 CREATE VIEW、以及降级为 exp.Command 的 RENAME/OPTIMIZE 确实会漏过，与 §1 非目标冲突，真白名单+单条约束+CTAS 归属裁定必须补。但“统一复用常量以消除重复 if/elif”本质是代码去重指引，并非字面要求把黑名单当白名单，故“自相矛盾”措辞偏重；核心缺口是拒绝清单未穷举，而非设计意图自相矛盾。
- **D-02** -> `AGREE`: 成立。spec §1 非目标只写了“先落盘再更新 bundle 的状态与失败报错语义”，未定义异常捕获、幂等键、bundle 状态迁移责任方。promote_metric_draft 改抛 ValueError 后，_wrap_node 记录 trace 即 re-raise，会导致整轮 invoke 抛异常、无审计、无用户回执、ReleaseBundle 永停 pending；且 insert-only 下先落盘再更新 bundle 的重放会撞 DUPLICATE_METRIC_EXISTS 而非幂等。属安全与失败路径硬伤，必须补提交失败矩阵。
- **D-03** -> `AGREE`: 成立。ports.py 的 HubClient 只有 upsert_metric_draft / promote_metric_draft，无 read_metric_draft；spec 也未在 AgentState 定义内存态 metric_draft。通道 3 以 draft_metric_path 非空为触发却要“读取草稿 MetricSpec”，实现者只能按路径直读 hub 的 data_pool 文件，违反控制面只走 HubClient 的分层约定。二择一（State 内存字段或 HubClient.read_metric_draft）写进 §3.1 是必要契约补齐。
- **D-04** -> `AGREE`: 成立。spec §4.1.7/§4.2.7 硬编码 metric_owner / data_eng_owner，AM-09/AM-13 据此断言，但 spec 全文未指定两条路径的 approval_mode，也未定义 TABLE_CREATE 的 stage_queue；审批域若由 approval_mode 与 current_stage 派生，bundled 默认下会落空兜底，导致同一 AM 在两种模式下红绿不一致。建议在 AM 输入中显式写 approval_mode、stage 与期望 approver_domain，属低成本可复现修复。
- **D-05** -> `PARTIAL`: 方言优先级未定义这点成立：intent_classify 新增 target_dialect 后来源确实变为 LLM 字段、mentioned_dialects、表级 engine_dialect、默认方言四处，spec 未给优先级，存在按错方言出 SQL 的风险，需补优先级表并声明不覆盖已唯一确定的表级方言。但“graph.py:698 第三处使用点”的引用我未能从可见代码完全复核，若该离线 ETL 分支确实用到该常量需列入 §2C 与 §5，否则属误计；建议作者以实际 grep 结果为准，不先入为主认定为第三处。
- **D-06** -> `PARTIAL`: 部分成立。DDL 校验失败后 guardrails 强制 retry_action=False 直接 BLOCK、且新 Prompt 未定义非 JSON/空串/围栏/多语句/超时的处置，确属 spec 缺口，需补 DDL 失败是否接入 FEEDBACK_RETRY（上限 1 次）与降级审计。但“JSON 解析失败一律回落离线模板或重试”对已有 escape hatch 的 prompt 体系可能属过度要求；建议按既有 SQL 链路的同构策略补齐即可，不必为每种格式噪声单列分支。
- **D-07** -> `AGREE`: 成立。§2C 要求离线检测破坏性/敏感导出意图并 BLOCKED，但未定义检测词表载体；§2B 例外条款仅授权为新增一级意图提供离线回退词表，不覆盖这第三类词表，纪律与实现自相矛盾。且 AM-05 按具体变量名做静态扫描，改名重引同类业务语义正则不会被拦，退场治理留有回潮口子。数据驱动词表清单 + 白名单式扫描 + 扩写例外条款是必要收口。
- **D-08** -> `AGREE`: 成立。AM-16 与 §4.2 同处均写“BLOCKED(AMBIGUOUS_TARGET_SOURCE) 或 clarify”，二者分别对应 blocked_refusal 与 clarify interrupt 两条完全不同的节点路径与状态，Red-First TDD 无法先写出唯一的红断言，等于该验收无确定标准。单值化为“未指定→clarify、多源冲突→BLOCKED”两条，或显式给定断言集合，属可验证性硬要求。

## 非阻断建议（Non-Blocking Suggestions）

- AM-04 标为 L1 Unit，但三通道隔离需构建 graph 与 state，建议改标 L3 或明确为节点级单测，使层级标注与成本一致。
- allowed_statements 用 set 字面量（如 CREATE_TABLE）易散落拼写错误，建议改为 StrEnum 或模块级 frozenset 常量，并在 §3.1 列出全部合法取值。
- promote_metric_draft 的重复判定建议写成大小写不敏感的等值比较，并分别给出 metric_id / name / alias 三类冲突文案；命中 aliases 建议显式定义为集合相交而非子串匹配，避免新别名“销售额”撞到已有 name 造成过杀。
- §4.2 无 db 时 URN 回落为 {dialect}.ads.{table} 属隐式约定，建议改为必填或可配置，并说明与 blocked_table_patterns（如 ods_raw.*）的交互，避免隐式前缀把表落进被屏蔽命名空间。
- §6 声称 L1/L2/L3 均衡，建议补一张目录映射（unit、contract、integration）与 0-Token 全绿的 CI 命令，便于对照 docs/06 复跑。
- §5 迁移表可补一行说明 test_state_machine_doc_sync.py 不受本 spec 影响（不新增图节点），但新增 IntentType 会牵动 README 与 docs 的意图清单，避免实施时误判文档无需同步。
