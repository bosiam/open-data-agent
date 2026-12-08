"""Lightweight stdio MCP (Model Context Protocol) Server for open-data-agent.

Exposes oda-hub context recall, multi-dialect SQL AST guardrails, and domain SKILL.md
assets directly to AI CLI tools (Claude Code, Codex, Cursor, Antigravity) over JSON-RPC 2.0.

Usage:
    uv run python scripts/oda_mcp_server.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from oda_adapters.local_adapters import LocalFilesystemSkillAdapter
from oda_core.models import ContextRecallRequest, IntentType
from oda_core.security import SqlglotValidator
from oda_hub.in_process_client import InProcessHubClient
from oda_hub.yaml_repository import YamlFileHubRepository

REPO_ROOT = Path(__file__).resolve().parents[1]

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "oda_recall_context",
        "description": (
            "Intent-gated metadata recall (metrics, dual-table catalog, jobs, lineage) "
            "with blacklist filtering."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural language data question"},
                "intent": {
                    "type": "string",
                    "enum": ["data_query", "bi_dashboard", "etl_or_stream", "data_ingestion"],
                    "default": "data_query",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "oda_validate_sql",
        "description": (
            "Validate SQL/DDL via L1 multi-dialect SqlglotValidator "
            "(No-Delete, blacklist, safe LIMIT)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string"},
                "dialect": {"type": "string", "default": "sqlite"},
                "allow_ddl": {"type": "boolean", "default": False},
            },
            "required": ["sql"],
        },
    },
    {
        "name": "oda_list_skills",
        "description": "List available domain SKILL.md summaries (progressive disclosure).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "oda_load_skill",
        "description": "Load full instructions for a specific domain SKILL.md asset.",
        "inputSchema": {
            "type": "object",
            "properties": {"skill_id": {"type": "string"}},
            "required": ["skill_id"],
        },
    },
]


class OdaMcpServer:
    """Zero-extra-dependency JSON-RPC 2.0 MCP server wrapping oda-hub & oda-core."""

    def __init__(self, data_pool_dir: Path | None = None, skills_dir: Path | None = None) -> None:
        self.repo = YamlFileHubRepository(data_pool_dir or (REPO_ROOT / "data_pool"))
        self.hub = InProcessHubClient(self.repo)
        self.validator = SqlglotValidator()
        self.skills = LocalFilesystemSkillAdapter(skills_dir or (REPO_ROOT / "skills"))

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any]:
        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "serverInfo": {"name": "open-data-agent-mcp", "version": "0.2.0"},
                    "capabilities": {"tools": {}},
                },
            }

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}

        if method == "tools/call":
            tool_name = params.get("name", "")
            args = params.get("arguments") or {}
            try:
                payload = self._call_tool(tool_name, args)
                text = json.dumps(payload, ensure_ascii=False)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": text}]},
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": str(exc)},
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def _call_tool(self, name: str, args: dict[str, Any]) -> Any:
        if name == "oda_recall_context":
            intent = IntentType(args.get("intent", "data_query"))
            resp = self.hub.recall_context(
                ContextRecallRequest(canonical_query=args["query"], intent=intent)
            )
            return resp.model_dump(mode="json")

        if name == "oda_validate_sql":
            blacklists = self.hub.list_blacklists()
            res = self.validator.validate_safe(
                args["sql"],
                dialect=args.get("dialect", "sqlite"),
                blacklists=blacklists,
                allow_ddl=bool(args.get("allow_ddl", False)),
            )
            return res.model_dump(mode="json")

        if name == "oda_list_skills":
            return {"skills": self.skills.list_skill_summaries()}

        if name == "oda_load_skill":
            sid = args["skill_id"]
            return {"skill_id": sid, "content": self.skills.load_skill(sid)}

        raise ValueError(f"Unknown tool: {name}")


def main() -> None:
    server = OdaMcpServer()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        req = json.loads(line)
        resp = server.handle_request(req)
        sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
