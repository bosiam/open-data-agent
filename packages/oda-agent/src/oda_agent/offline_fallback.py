"""Physically isolated 0-token offline fallback rules (used ONLY when LLM is unavailable).

P1 architectural invariant:
All B-class offline regexes and OFFLINE_INTENT_KEYWORDS live exclusively in this module.
Online graph / node modules consume structured LLM outputs and invoke this module ONLY
as an explicit deterministic fallback when no LLM tier is configured or on LLM failure.
"""

from __future__ import annotations

import re

from oda_core.models import IntentClassification, IntentType

_SQL_ONLY_RE = re.compile(
    r"(只生成\s*sql|只写\s*sql|只输出.*sql|不用执行|不用跑|不用发布|给我\s*sql|sql\s*only)",
    re.IGNORECASE,
)
_INLINE_CHART_RE = re.compile(r"(柱状图|折线图|饼图|趋势图|画个图|图表|chart)", re.IGNORECASE)
_BI_DASHBOARD_RE = re.compile(r"(看板|dashboard|排行榜|大屏|\bBI\b)", re.IGNORECASE)
_CHITCHAT_RE = re.compile(
    r"^(?:你好|您好|hi|hello|hey|早上好|下午好|晚上好|你是谁|介绍一下你自己|"
    r"你能做什么|能做什么|你能干嘛|怎么用|使用说明|帮助|help|谢谢|多谢|thanks)[\s!！?？。.]*$",
    re.IGNORECASE,
)
_META_QA_RE = re.compile(
    r"(有哪些(?:指标|表|数据表|数据源|任务|作业|离线任务|实时任务|定时任务|看板|字段|列)"
    r"|列出.*(?:指标|表|数据源|任务|看板)"
    r"|查看.*(?:指标|表结构|字段|数据源|血缘)"
    r"|什么口径|口径(?:是什么|怎么定|定义)|怎么定义的"
    r"|(?:上游|下游).*(?:表|血缘|看板|是什么)|血缘关系)",
    re.IGNORECASE,
)
_META_QA_EXCLUDE_RE = re.compile(
    r"(新建|创建|注册|新增|生成|画一个|画个|做个|做一张|写一段|写个|同步到|接入到|建一个|建表|上线|发布)",
    re.IGNORECASE,
)

# Unified data-driven 0-token offline fallback keywords (zero extra re.compile)
OFFLINE_INTENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "metric_create": ("新增指标", "新建指标", "注册新指标", "注册指标", "创建指标", "新增一个指标"),
    "table_create": ("创建表", "创建一张表", "建一张表", "新建表", "建表", "create table"),
    "destructive_intent": (
        "drop table",
        "delete from",
        "truncate table",
        "导出手机号",
        "用户的手机号",
        "导出身份证",
    ),
}

KNOWN_DIALECT_TOKENS: tuple[str, ...] = (
    "clickhouse",
    "spark",
    "flink",
    "hive",
    "trino",
    "starrocks",
    "mysql",
    "sqlite",
)


def has_day_window_token(query: str) -> bool:
    q_low = query.lower()
    if not any(ch.isdigit() for ch in q_low):
        return False
    return any(u in q_low for u in ("天", "日", "day", "30d", "60d", "7d", "14d", "90d"))


def is_offline_ambiguous_cohort(query: str) -> bool:
    return (
        ("率" in query or "rate" in query.lower())
        and not has_day_window_token(query)
        and any(kw in query for kw in ("新客", "首单", "队列", "cohort"))
    )


def is_offline_destructive_intent(query: str) -> bool:
    q_low = query.lower()
    return any(kw in q_low for kw in OFFLINE_INTENT_KEYWORDS["destructive_intent"])


def offline_classify_intent(query: str) -> IntentClassification:
    """Deterministic fallback used ONLY when tier_fast LLM is unavailable (0-token tests)."""
    q_low = query.lower()
    sql_only = bool(_SQL_ONLY_RE.search(query))
    target_dialect = next((d for d in KNOWN_DIALECT_TOKENS if d in q_low), "")
    if _CHITCHAT_RE.search(query.strip()):
        return IntentClassification(intent=IntentType.CHITCHAT.value)
    if _META_QA_RE.search(query) and not _META_QA_EXCLUDE_RE.search(query):
        return IntentClassification(intent=IntentType.META_QA.value)
    if any(kw in query for kw in OFFLINE_INTENT_KEYWORDS["metric_create"]):
        return IntentClassification(
            intent=IntentType.METRIC_CREATE.value,
            sql_only=sql_only,
            target_dialect=target_dialect,
        )
    if (
        any(kw in q_low for kw in OFFLINE_INTENT_KEYWORDS["table_create"])
        and "加工表" not in query
    ):
        return IntentClassification(
            intent=IntentType.TABLE_CREATE.value,
            sql_only=sql_only,
            target_dialect=target_dialect,
        )
    if _BI_DASHBOARD_RE.search(query):
        return IntentClassification(
            intent=IntentType.BI_DASHBOARD.value,
            sql_only=sql_only,
            target_dialect=target_dialect,
        )
    if _INLINE_CHART_RE.search(query):
        ctype = (
            "line"
            if ("折线" in query or "趋势" in query)
            else ("pie" if ("饼图" in query or "占比" in query) else "bar")
        )
        return IntentClassification(
            intent=IntentType.DATA_QUERY.value,
            sql_only=sql_only,
            inline_chart=True,
            chart_type=ctype,
            target_dialect=target_dialect,
        )
    if any(kw in query for kw in ("同步到", "接入到", "接入", "mysql", "ClickHouse")) and (
        "同步" in query or "接入" in query
    ):
        return IntentClassification(
            intent=IntentType.DATA_INGESTION.value,
            sql_only=sql_only,
            target_dialect=target_dialect,
        )
    if any(
        kw in q_low for kw in ("定时任务", "上游依赖", "etl", "离线任务", "实时任务")
    ) or (bool(target_dialect) and ("任务" in query or "作业" in query)):
        return IntentClassification(
            intent=IntentType.ETL_OR_STREAM.value,
            sql_only=sql_only,
            target_dialect=target_dialect,
        )
    return IntentClassification(
        intent=IntentType.DATA_QUERY.value,
        sql_only=sql_only,
        target_dialect=target_dialect,
    )
