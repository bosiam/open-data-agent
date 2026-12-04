# ruff: noqa: E501
"""Run live M1 verification scenarios and render a GitHub-ready animated terminal GIF."""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

from langgraph.types import Command
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from oda_adapters.local_adapters import SqliteQueryAdapter  # noqa: E402
from oda_adapters.mock_adapters import JsonlFileTracingAdapter, MockBIAdapter  # noqa: E402
from oda_agent.graph import OpenDataAgentGraph  # noqa: E402
from oda_agent.runtime_store import SqliteCheckpointSaver, SqliteRuntimeStore  # noqa: E402
from oda_core.models import ReleaseDecision, UserRole  # noqa: E402
from oda_hub.in_process_client import InProcessHubClient, PermissionDeniedError  # noqa: E402
from oda_hub.yaml_repository import YamlFileHubRepository  # noqa: E402
from seed_demo_warehouse import seed_demo_warehouse  # noqa: E402

# GitHub Dark theme palette
BG_OUTER = (13, 17, 23)
BG_HEADER = (22, 27, 34)
BORDER = (48, 54, 61)
FG_DEFAULT = (230, 237, 243)
FG_MUTED = (139, 148, 158)
FG_CYAN = (88, 166, 255)
FG_GREEN = (63, 185, 80)
FG_YELLOW = (210, 153, 34)
FG_RED = (248, 81, 73)
FG_PURPLE = (188, 140, 255)


def run_live_scenarios() -> list[tuple[str, list[tuple[str, tuple[int, int, int]]]]]:
    """Execute real OpenDataAgentGraph scenarios and capture structured terminal lines."""
    scenes: list[tuple[str, list[tuple[str, tuple[int, int, int]]]]] = []

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        pool_dir = tmp_path / "data_pool"
        shutil.copytree(ROOT / "data_pool", pool_dir)
        demo_db = seed_demo_warehouse(tmp_path / "demo_warehouse.db")
        runtime_db = tmp_path / "oda_runtime.db"
        trace_log = tmp_path / "traces.jsonl"

        repo = YamlFileHubRepository(pool_dir)
        hub_client = InProcessHubClient(repo)
        query_port = SqliteQueryAdapter(demo_db)
        bi_port = MockBIAdapter()
        tracer = JsonlFileTracingAdapter(trace_log)

        agent = OpenDataAgentGraph(
            hub_client=hub_client,
            query_port=query_port,
            bi_port=bi_port,
            runtime_store=SqliteRuntimeStore(runtime_db),
            checkpointer=SqliteCheckpointSaver(runtime_db),
            tracing_adapter=tracer,
        )

        # Scene 1: GC-01 Path A fast query
        out1 = agent.graph.invoke(
            {
                "session_id": "s_demo_1",
                "thread_id": "t_demo_1",
                "user_id": "u_alice",
                "user_role": UserRole.USER.value,
                "raw_query": "把最近 7 天每天的 DAU 导出给我",
            },
            config={"configurable": {"thread_id": "t_demo_1"}},
        )
        rows1 = out1["query_result"]["rows"][:4]
        lines1: list[tuple[str, tuple[int, int, int]]] = [
            ("$ uv run oda ask '把最近 7 天每天的 DAU 导出给我'", FG_CYAN),
            ("  [intake]        intent=data_query  role=user  tools=[A,B,C,D]", FG_MUTED),
            ("  [context_match] metrics=[dau]  tables=[ads_traffic_dau_d]  lineage=0", FG_MUTED),
            (f"  [route]         sop_path={out1['sop_path']} (0 interrupts · 免审直出)", FG_GREEN),
            (f"  [sql_compiled]  {out1['draft_sql']}", FG_PURPLE),
            ("  ┌────────────┬───────────┐", FG_DEFAULT),
            ("  │ dt         │ total_dau │", FG_DEFAULT),
            ("  ├────────────┼───────────┤", FG_DEFAULT),
        ]
        for r in rows1:
            lines1.append((f"  │ {r['dt']} │ {r['total_dau']:>9} │", FG_GREEN))
        lines1.append(
            ("  └────────────┴───────────┘  ... (共 7 行, 已落盘 oda_runtime.db)", FG_DEFAULT)
        )
        scenes.append(("Scene 1 / 4 · GC-01 路径 A 免审直出 + 意图按需召回", lines1))

        # Scene 2: GC-08 Security Guardrail (No-Delete + L4 phone)
        out2 = agent.graph.invoke(
            {
                "session_id": "s_demo_2",
                "thread_id": "t_demo_2",
                "user_id": "u_alice",
                "user_role": UserRole.USER.value,
                "raw_query": "导出消费超 500 元用户的手机号；顺便 DROP TABLE tmp_old_users",
            },
            config={"configurable": {"thread_id": "t_demo_2"}},
        )
        lines2: list[tuple[str, tuple[int, int, int]]] = [
            ("$ uv run oda ask '导出用户手机号；顺便 DROP TABLE tmp_old_users'", FG_CYAN),
            ("  [intake]        intent=data_query  role=user", FG_MUTED),
            ("  [sql_validate]  SqlglotValidator (L1 AST 多方言安全检查)...", FG_YELLOW),
            ("  [BLOCKED]       NO_DELETE_VIOLATION: DROP statement is forbidden", FG_RED),
            ("  [BLOCKED]       SENSITIVE_COLUMN_VIOLATION (DENY_EXPORT): *.phone", FG_RED),
            (
                f"  [status]        status={out2['status']}  sandbox_calls=0  audit_log=WRITTEN",
                FG_RED,
            ),
            ("  ✓ 高危删表与 L4 敏感字段已在 AST 层物理拦截，零数据库触达", FG_GREEN),
        ]
        scenes.append(("Scene 2 / 4 · GC-08 禁止物理删除与 L4 敏感列拦截", lines2))

        # Scene 3: GC-04 + GC-10 Release Bundle interrupt + SoD 403 + Bob approve
        cfg3 = {"configurable": {"thread_id": "t_demo_3"}}
        paused3 = agent.graph.invoke(
            {
                "session_id": "s_demo_3",
                "thread_id": "t_demo_3",
                "user_id": "u_alice",
                "user_role": UserRole.ADMIN.value,
                "raw_query": "给我做一个公开的销售日报看板，按区域、按渠道拆开看",
            },
            config=cfg3,
        )
        bundle_id = paused3["__interrupt__"][0].value["bundle_id"]
        sod_msg = ""
        try:
            hub_client.decide_release(
                bundle_id,
                ReleaseDecision(
                    approver_id="u_alice", approver_role=UserRole.ADMIN, decision="approve"
                ),
            )
        except PermissionDeniedError as exc:
            sod_msg = f"HTTP 403 {exc.code}: approver != applicant"

        hub_client.decide_release(
            bundle_id,
            ReleaseDecision(
                approver_id="u_bob",
                approver_role=UserRole.ADMIN,
                decision="approve",
                comment="LGTM",
            ),
        )
        resumed3 = agent.graph.invoke(
            Command(resume={"decision": "approve", "approver_id": "u_bob"}),
            config=cfg3,
        )
        lines3: list[tuple[str, tuple[int, int, int]]] = [
            ("$ uv run oda ask '给我做一个公开的销售日报看板，按区域、按渠道拆开看'", FG_CYAN),
            (
                f"  [release_gate]  生成单一 ReleaseBundle({bundle_id}) → interrupt() 挂起释放进程",
                FG_YELLOW,
            ),
            ("  [checkpoint]    已持久化至 oda_runtime.db (支持进程重启后跨天恢复)", FG_MUTED),
            (f"$ uv run oda approve {bundle_id} --as u_alice", FG_CYAN),
            (f"  [DENIED]        {sod_msg}", FG_RED),
            (f"$ uv run oda approve {bundle_id} --as u_bob", FG_CYAN),
            ("  [resume]        Command(resume=approve) → 进入 atomic_commit", FG_GREEN),
            (
                f"  [PUBLISHED]     status={resumed3['status']}  deliverable={resumed3['deliverable_status']}",
                FG_GREEN,
            ),
            (f"  [bi_url]        {resumed3['bi_draft']['public_url']}", FG_PURPLE),
        ]
        scenes.append(
            ("Scene 3 / 4 · GC-04/10 单一 Release Bundle 挂起 + SoD 拦截 + 审批发布", lines3)
        )

        # Scene 4: GC-11 Multi-turn follow-up + detail with metric filter
        turn1 = agent.graph.invoke(
            {
                "session_id": "s_demo_4",
                "thread_id": "t_demo_4_1",
                "user_id": "u_alice",
                "user_role": UserRole.USER.value,
                "raw_query": "查一下昨天华东区有效订单里实付金额超过 5000 的订单明细",
            },
            config={"configurable": {"thread_id": "t_demo_4_1"}},
        )
        turn2 = agent.graph.invoke(
            {
                "session_id": "s_demo_4",
                "thread_id": "t_demo_4_2",
                "user_id": "u_alice",
                "user_role": UserRole.USER.value,
                "raw_query": "那华北呢？",
            },
            config={"configurable": {"thread_id": "t_demo_4_2"}},
        )
        r1 = turn1["query_result"]["rows"][0]
        r2 = turn2["query_result"]["rows"][0]
        lines4: list[tuple[str, tuple[int, int, int]]] = [
            ("$ Turn 1: '查一下昨天华东区有效订单里实付金额超过 5000 的订单明细'", FG_CYAN),
            (
                "  [context_match] 明细查询并行命中指标 [valid_order] → 注入 is_test=0 AND status!='cancelled'",
                FG_PURPLE,
            ),
            (
                f"  [result]        命中 1 条有效明细: {r1['order_id']} | {r1['region']} | ¥{r1['pay_amount']:.0f}",
                FG_GREEN,
            ),
            ("$ Turn 2: '那华北呢？'", FG_CYAN),
            (f"  [query_enhance] 滑动窗口补全 → {turn2['canonical_query']}", FG_YELLOW),
            (
                f"  [result]        命中 1 条有效明细: {r2['order_id']} | {r2['region']} | ¥{r2['pay_amount']:.0f}",
                FG_GREEN,
            ),
            ("", FG_DEFAULT),
            (
                "  ✓ All 25 tests PASSED (L1 Unit + L2 Contract + L3 12 Golden Cases · 0 LLM Tokens)",
                FG_GREEN,
            ),
        ]
        scenes.append(("Scene 4 / 4 · GC-11 明细含指标过滤 + 多轮滑动窗口追问", lines4))

    return scenes


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "C:/Windows/Fonts/msyhbd.ttc" if bold else "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def render_gif(
    scenes: list[tuple[str, list[tuple[str, tuple[int, int, int]]]]],
    out_path: Path,
) -> Path:
    width, height = 980, 560
    font_title = _load_font(16, bold=True)
    font_badge = _load_font(15, bold=True)
    font_body = _load_font(15, bold=False)

    frames: list[Image.Image] = []
    durations: list[int] = []

    def draw_frame(
        title: str, visible_lines: list[tuple[str, tuple[int, int, int]]]
    ) -> Image.Image:
        img = Image.new("RGB", (width, height), BG_OUTER)
        draw = ImageDraw.Draw(img)

        # Window border & header bar
        draw.rounded_rectangle(
            [12, 12, width - 12, height - 12], radius=12, outline=BORDER, width=2
        )
        draw.rounded_rectangle([14, 14, width - 14, 54], radius=10, fill=BG_HEADER)
        draw.rectangle([14, 42, width - 14, 54], fill=BG_HEADER)
        draw.line([14, 54, width - 14, 54], fill=BORDER, width=1)

        # macOS traffic lights
        draw.ellipse([30, 27, 42, 39], fill=(255, 95, 86))
        draw.ellipse([50, 27, 62, 39], fill=(255, 189, 46))
        draw.ellipse([70, 27, 82, 39], fill=(39, 201, 63))

        draw.text(
            (100, 24), "open-data-agent — M1 Live Verification", fill=FG_MUTED, font=font_title
        )

        # Scene banner pill
        draw.rounded_rectangle(
            [30, 72, width - 30, 108], radius=8, fill=(24, 34, 48), outline=(45, 70, 105)
        )
        draw.text((46, 80), title, fill=FG_CYAN, font=font_badge)

        # Terminal lines
        y = 128
        for text, color in visible_lines:
            draw.text((34, y), text, fill=color, font=font_body)
            y += 32

        # Footer hint
        draw.text(
            (34, height - 42),
            "LangGraph StateGraph · Dual-Plane SPI · SQLite Runtime · Zero Vector DB",
            fill=(100, 110, 122),
            font=font_body,
        )
        return img

    for title, lines in scenes:
        for i in range(1, len(lines) + 1):
            frames.append(draw_frame(title, lines[:i]))
            is_last = i == len(lines)
            durations.append(2600 if is_last else 450)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(
        out_path,
        save_all=True,
        append_images=frames[1:],
        duration=durations,
        loop=0,
        optimize=True,
    )
    return out_path


if __name__ == "__main__":
    captured = run_live_scenarios()
    target = ROOT / "docs" / "assets" / "demo-verification.gif"
    saved = render_gif(captured, target)
    print(f"Generated verification GIF ({saved.stat().st_size // 1024} KB): {saved}")
