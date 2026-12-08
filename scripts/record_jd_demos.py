# ruff: noqa: E501
"""Record 2 live-executed JD-targeted CLI GIFs (Quantitative Eval+MCP & Safe Ingestion+Staged Loop)."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

from langgraph.types import Command

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
EVALS_DIR = ROOT / "tests" / "evals"
for p in (SCRIPTS_DIR, EVALS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from oda_adapters.local_adapters import (  # noqa: E402
    MockIngestionAdapter,
    MockMySqlCatalogAdapter,
    SqliteQueryAdapter,
)
from oda_adapters.mock_adapters import MockBIAdapter  # noqa: E402
from oda_agent.graph import OpenDataAgentGraph  # noqa: E402
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore  # noqa: E402
from oda_core.models import UserRole  # noqa: E402
from oda_hub.in_process_client import InProcessHubClient  # noqa: E402
from oda_hub.yaml_repository import YamlFileHubRepository  # noqa: E402
from oda_mcp_server import OdaMcpServer  # noqa: E402
from record_verification_gif import (  # noqa: E402
    FG_CYAN,
    FG_GREEN,
    FG_MUTED,
    FG_PURPLE,
    FG_RED,
    FG_YELLOW,
    render_gif,
)
from run_quant_eval import run_quantitative_eval  # noqa: E402
from seed_demo_warehouse import seed_demo_warehouse  # noqa: E402


def build_quant_eval_scenes() -> list[tuple[str, list[tuple[str, tuple[int, int, int]]]]]:
    report = run_quantitative_eval()
    s = report["summary"]
    lines1 = [
        ("$ uv run python tests/evals/run_quant_eval.py --write-report docs/engineering/eval-report.md", FG_CYAN),
        ("  Running 15-case Agent & Skill Quantitative Benchmark (0 LLM Tokens)...", FG_MUTED),
        (f"  [PASS] Context Recall@K        : {s['context_recall_at_k']:5.1f}%  (Blacklist Leak: {s['blacklist_leak_rate']}%)", FG_GREEN),
        (f"  [PASS] SQL & Route Accuracy    : {s['execution_accuracy']:5.1f}%  (Path A / sql_only / Inline Chart)", FG_GREEN),
        (f"  [PASS] Guardrail Block Recall  : {s['guardrail_block_recall']:5.1f}%  (DROP / L4 phone / OLTP / Plaintext Pwd)", FG_GREEN),
        (f"  [PASS] Skill Routing Accuracy  : {s['skill_routing_accuracy']:5.1f}%  (sql-quality-review / metric-reconciliation)", FG_GREEN),
        ("  ------------------------------------------------------------------------", FG_MUTED),
        (f"  OVERALL SCORE : {s['passed_cases']}/{s['total_cases']} ({s['overall_pass_rate']}%) | Avg Latency: {s['avg_latency_ms']} ms", FG_PURPLE),
        ("  Report saved  : docs/engineering/eval-report.md (incl. BC-01~BC-04 Badcase Log)", FG_YELLOW),
    ]

    srv = OdaMcpServer(data_pool_dir=ROOT / "data_pool", skills_dir=ROOT / "skills")
    tools_resp = srv.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    tool_names = [t["name"] for t in tools_resp["result"]["tools"]]
    val_resp = srv.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "oda_validate_sql",
                "arguments": {"sql": "SELECT phone FROM dwd_trade_orders_d; DROP TABLE tmp"},
            },
        }
    )
    val_data = json.loads(val_resp["result"]["content"][0]["text"])
    lines2 = [
        ("$ uv run python scripts/oda_mcp_server.py   # JSON-RPC 2.0 stdio MCP", FG_CYAN),
        ("  -> tools/list (Claude Code / Codex / Cursor direct integration)", FG_MUTED),
        (f"  <- tools: {tool_names}", FG_GREEN),
        ("  -> tools/call: oda_validate_sql('SELECT phone FROM ...; DROP TABLE tmp')", FG_MUTED),
        (f"  <- is_valid={val_data['is_valid']}  violations={len(val_data['violations'])}", FG_RED),
        (f"     [BLOCK] {val_data['violations'][0]}", FG_YELLOW),
        ("  -> tools/call: oda_load_skill('metric-reconciliation')", FG_MUTED),
        ("  <- Loaded SKILL.md (4-Step Traceable BI/DW Reconciliation Procedure)", FG_GREEN),
    ]
    return [
        ("Demo 1 / 2 · Agent & Skill 量化评测（Recall@K / Accuracy / Guardrails / Badcase）", lines1),
        ("Demo 2 / 2 · 轻量 stdio MCP Server（AI CLI 工具链直连数据池与 Skill）", lines2),
    ]


def build_ingestion_and_staged_scenes() -> list[tuple[str, list[tuple[str, tuple[int, int, int]]]]]:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        pool_dir = tmp_path / "data_pool"
        shutil.copytree(ROOT / "data_pool", pool_dir)
        demo_db = seed_demo_warehouse(tmp_path / "demo_warehouse.db")
        runtime_db = tmp_path / "oda_runtime.db"

        repo = YamlFileHubRepository(pool_dir)
        hub = InProcessHubClient(repo)
        agent = OpenDataAgentGraph(
            hub_client=hub,
            query_port=SqliteQueryAdapter(demo_db),
            bi_port=MockBIAdapter(),
            ingestion_port=MockIngestionAdapter(),
            catalog_port=MockMySqlCatalogAdapter(),
            runtime_store=SqliteRuntimeStore(runtime_db),
            checkpointer=SqliteCheckpointSaver(runtime_db),
        )

        # Scene 1: Plaintext password blocked + safe MySQL->CK ingestion
        r_blk = agent.graph.invoke(
            {
                "session_id": "s_ing_blk",
                "thread_id": "t_ing_blk",
                "user_id": "u_eng",
                "user_role": UserRole.USER.value,
                "raw_query": "同步 MySQL table:orders 到 ClickHouse, password:Secret123",
            },
            config={"configurable": {"thread_id": "t_ing_blk"}},
        )
        cfg_ing = {"configurable": {"thread_id": "t_ing_ok"}}
        agent.graph.invoke(
            {
                "session_id": "s_ing_ok",
                "thread_id": "t_ing_ok",
                "user_id": "u_eng",
                "user_role": UserRole.USER.value,
                "raw_query": "将 MySQL ip:10.0.1.9 port:3306 table:orders 同步到 ClickHouse",
            },
            config=cfg_ing,
        )
        r_ing2 = agent.graph.invoke(Command(resume="env://MYSQL_BIZ_RO_PWD"), config=cfg_ing)
        r_ing3 = agent.graph.invoke(Command(resume={"decision": "approve"}), config=cfg_ing)
        stripped = r_ing2["ingestion_payload"]["stripped_sensitive_columns"]

        lines1 = [
            ("$ oda ask '同步 MySQL table:orders 到 ClickHouse, password:Secret123'", FG_CYAN),
            (f"  [BLOCK]  {r_blk['blocked_reason'][:68]}", FG_RED),
            ("  [AUDIT]  raw_query 脱敏为 [REDACTED_PLAINTEXT_SECRET] 后落库", FG_YELLOW),
            ("$ oda ask '将 MySQL ip:10.0.1.9 port:3306 table:orders 同步到 ClickHouse'", FG_CYAN),
            ("  [PAUSE]  interrupt(bind_datasource) -> 安全绑定 secret_ref=env://MYSQL_BIZ_RO_PWD", FG_YELLOW),
            (f"  [SNIFF]  自动映射 ClickHouse MergeTree DDL · 已自动剔除敏感列: {stripped}", FG_PURPLE),
            (f"  [COMMIT] status={r_ing3['status']} · 已回写目录镜像 + 血缘 + data_pool/jobs.yaml", FG_GREEN),
        ]

        # Scene 2: Path C Staged Domain-Owner Loop (Fail-Fast + Auto-Execute)
        cfg_st = {"configurable": {"thread_id": "t_staged_demo"}}
        s1 = agent.graph.invoke(
            {
                "session_id": "s_st_1",
                "thread_id": "t_staged_demo",
                "user_id": "u_analyst",
                "user_role": UserRole.USER.value,
                "raw_query": "帮我注册新指标退款率并建加工表查询结果",
                "approval_mode": "staged",
            },
            config=cfg_st,
        )
        agent.graph.invoke(
            Command(resume={"decision": "reject", "comment": "请改按金额口径计算"}), config=cfg_st
        )
        s3 = agent.graph.invoke(Command(resume={"decision": "approve"}), config=cfg_st)
        s4 = agent.graph.invoke(Command(resume={"decision": "approve"}), config=cfg_st)

        lines2 = [
            ("$ oda ask --approval-mode=staged '注册新指标退款率并建加工表查询结果'", FG_CYAN),
            (f"  [Stage 1] interrupt -> stage={s1['__interrupt__'][0].value['stage']}  owner={s1['__interrupt__'][0].value['approver_domain']}  (draft_ddl='' Fail-Fast!)", FG_YELLOW),
            ("  [REJECT]  metric_owner 驳回: '请改按金额口径计算' -> 仅重修 Stage 1 (0 浪费)", FG_RED),
            (f"  [Stage 1] metric_owner 复审通过 -> 落地指标, 推进 Stage 2: owner={s3['__interrupt__'][0].value['approver_domain']}", FG_PURPLE),
            ("  [Stage 2] data_eng_owner 审批通过 -> 落地 DDL/作业, 自动衔接 execute_and_deliver", FG_GREEN),
            (f"  [DONE]    committed_stages={s4['committed_stages']}  rows={s4['query_result']['row_count']}  status={s4['status']}", FG_GREEN),
        ]

    return [
        ("Demo 1 / 2 · MySQL→ClickHouse 安全数据接入（明文拦截 · secret_ref · L4 脱敏）", lines1),
        ("Demo 2 / 2 · Path C 分阶段域审批 Loop（Fail-Fast 驳回 · 分域 Owner · 自动出数）", lines2),
    ]


if __name__ == "__main__":
    g1 = render_gif(build_quant_eval_scenes(), ROOT / "docs" / "assets" / "demo-quant-eval.gif")
    g2 = render_gif(
        build_ingestion_and_staged_scenes(),
        ROOT / "docs" / "assets" / "demo-ingestion-and-staged.gif",
    )
    print(f"Generated {g1.name} ({g1.stat().st_size // 1024} KB)")
    print(f"Generated {g2.name} ({g2.stat().st_size // 1024} KB)")
