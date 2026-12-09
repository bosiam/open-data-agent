# Open Data Agent (`open-data-agent`)

[中文文档](README.md) | English

> An open-source, vendor-neutral **Enterprise Data Agent Platform** built on **LangGraph deterministic state machines**, a **Dual-Plane (Control Hub + Execution Skills/SPI)** architecture, and a **lightweight pure-Python local quickstart** (no external middleware required).

![Open Data Agent Live Verification](docs/assets/demo-verification.gif)

<details>
<summary>▶ Scene Demo 1: Quantitative Agent &amp; Skill Evaluation (Recall@K / Accuracy / Badcase Log) + stdio MCP Server</summary>

![Quantitative Eval & MCP Demo](docs/assets/demo-quant-eval.gif)

</details>

<details>
<summary>▶ Scene Demo 2: Safe MySQL → ClickHouse Ingestion (Plaintext Secret Redaction / L4 Stripping) + Staged Domain-Owner Loop</summary>

![Safe Ingestion & Staged Approval Demo](docs/assets/demo-ingestion-and-staged.gif)

</details>

## Architecture Overview (Dual-Plane + Pull/Push Lineage)

![Open Data Agent Architecture](docs/assets/architecture.svg)

## Core Highlights

- **Dual-Plane Architecture (Control Hub + Execution SPI)**:
  - **Control & Context Plane (`oda-hub`)**: Unified registry for data sources (`oltp_business` / `olap_warehouse` / `uploaded_file`), dual-table catalog mirrors & business overlays, static job catalog (`jobs.yaml`), metrics, lineage, blacklists, LLM routing, and domain-owner release approvals.
  - **Data & Execution Plane (`Skills → SPI Adapters`)**: Agent invokes `query_skill`, `ingestion_skill`, `batch_job_skill`, `stream_job_skill`, and `bi_skill` backed by pluggable SPI adapters (`oda-adapters`), reporting execution results and lineage back to `oda-hub`.
- **Modular Monolith (`oda-core`, `oda-hub`, `oda-agent`, `oda-adapters`)**: `oda-agent` never imports `oda-hub` storage directly; switches seamlessly between `InProcessHubClient` (MVP single process) and `HttpHubClient` (split deployment).
- **Adaptive 3-Path SOP + Staged Domain-Owner Approval Loop**:
  - **Path A (Zero-Gate Fast Path)**: Supports `sql_only` (0 DB calls, validated SQL only), read-only sandbox queries, **inline ECharts `chart_spec` without external BI**, and private BI drafts.
  - **Path B / C (Configurable `staged` / `bundled` Approvals)**: In `staged` mode, advances sequentially across domain owners (`metric_owner` → `data_eng_owner` → `bi_owner`) with Fail-Fast rejection and auto-execution on final commit; enforces configurable SoD (`approver != applicant`), plaintext secret redaction, OLTP protection, and **No Physical Delete**.
- **Intent-Driven Recall, Dual-Track Multi-Dialect SQL & Hybrid Retrieval**: Deterministic `SemanticPort` compilation for standard metrics + LLM/Dialect Hints for ad-hoc/DDL/ETL; built-in **in-memory Vector + BM25 RRF hybrid retrieval** with pluggable `VectorIndexPort` SPI for `pgvector`, Qdrant, or Milvus with zero LangGraph node changes.
- **Multi-Provider LLM & Full Observability**: Supports **Gemini**, OpenAI, DashScope, DeepSeek, Ollama/vLLM via `langchain-core` + `langchain-openai`, with per-step tracing ready for **Langfuse** / OpenTelemetry.

## 3-Minute Quickstart

```bash
cd open-data-agent
cp .env.example .env
# Fill in GEMINI_API_KEY (default: gemini-3.5-flash-lite), OPENAI_API_KEY, DASHSCOPE_API_KEY, or OLLAMA_BASE_URL

# 1. Run deterministic L1/L2/L3 test suite (70 tests, including 8 full-path trajectory checks)
uv sync --dev
uv run pytest -v

# 2. Run quantitative Agent & Skill evaluation (Recall@K / Accuracy / Guardrails + Badcase Report)
uv run python tests/evals/run_quant_eval.py --write-report docs/engineering/eval-report.md

# 3. Launch stdio MCP Server for AI CLI tools (Claude Code / Codex / Cursor)
uv run python scripts/oda_mcp_server.py

# 4. Start interactive CLI chat (prints per-turn [Trace <id>] path & latency; supports --proxy or .env HTTP_PROXY)
uv run python scripts/oda_cli.py chat --provider gemini
# In-chat commands: /trace [trace_id] (human-readable timeline) | /releases | /approve | /reject | /quit

# 5. Query human-readable execution trace timelines offline
uv run python scripts/oda_cli.py trace --last 30
uv run python scripts/oda_cli.py trace --trace-id <trace_id>

# 6. Or launch FastAPI Gateway + Swagger UI (http://127.0.0.1:8000/docs, includes GET /api/admin/traces)
uv run --with uvicorn python scripts/oda_cli.py serve --provider gemini

# 7. Run L4 live Gemini evaluation suite (8 open-ended/i18n/multi-turn/security cases)
uv run python tests/evals/run_live_eval.py
```

## Verification Results

| Test Layer | Scope | Result |
|---|---|---|
| **L1 Unit** | Fernet encryption & masking, No-Delete SQL AST, Blacklist, MySQL→CK DDL, per-tier model routing, prompt templates, `IntentType` route coverage & anti-hardcoding AST gate | ✅ **13/13 PASSED** (0 tokens) |
| **L2 SPI Contract** | `YamlFileHubRepository` dual-table isolation & `drift_warning`, No-Delete, SoD, `HybridRrfRetriever` (Vector+BM25 RRF), `SkillRegistryPort`, `OdaMcpServer` | ✅ **12/12 PASSED** (0 tokens) |
| **L3 Graph & API** | All **12 Golden Cases (`GC-01`–`GC-12`)** + 8 full-path trajectory tests (`META_QA` / `CHITCHAT` / staged loop / short-circuits) + MySQL→CK + Spark/Flink/Hive `sql_only` + inline ECharts + FastAPI `/api/admin/traces` | ✅ **45/45 PASSED** (0 tokens) |
| **Quantitative Eval** | `Context Recall@K` (100%, 0 leaks), SQL/Route Accuracy (100%), Guardrail Recall (100%), Skill Routing (100%) + Badcase Log ([eval-report.md](docs/engineering/eval-report.md)) | ✅ **15/15 PASSED** (0 tokens) |
| **L4 Live LLM Eval** | Live **`gemini-3.5-flash-lite`**: open-ended CN/EN queries, metric-filtered details, multi-turn follow-up, guardrails, SoD | ✅ **8/8 PASSED** |

## AI-Native Engineering Discipline & Reusable Assets

- **CLI Agent Workflow & 4 Hard Gates**: [AGENTS.md](AGENTS.md) (Claude Code / Codex engineering contract) + Red-First TDD + Independent Read-Only Reviewer;
- **Traceable Acceptance & Badcase Loop**: [docs/engineering/eval-report.md](docs/engineering/eval-report.md) (quantitative metrics + `BC-01`–`BC-04` root-cause log) & [docs/engineering/harness-changelog.md](docs/engineering/harness-changelog.md);
- **Reusable Domain Skills & MCP**: [skills/sql-quality-review/SKILL.md](skills/sql-quality-review/SKILL.md), [skills/metric-reconciliation/SKILL.md](skills/metric-reconciliation/SKILL.md), and [scripts/oda_mcp_server.py](scripts/oda_mcp_server.py) (JSON-RPC 2.0 stdio MCP).

## Scope & Roadmap

- **`v0.1.0` (Released)**: Modular 4-package monolith, YAML metadata pool + SQLite runtime persistence, LangGraph `StateGraph`, multi-dialect `sqlglot` L1 guardrails, interactive CLI & FastAPI Gateway, Gemini/OpenAI/DashScope/DeepSeek/Ollama support.
- **`v0.2` (In Progress)**: ✅ Completed Mock MySQL→ClickHouse ingestion, `jobs.yaml`, `sql_only`, staged domain-owner approval loop, and inline ECharts without external BI; next up: Excel/CSV auto-ingest, `SqlAlchemyHubRepository` (Postgres) + Web Admin Console, and Metric Data API gateway.
- **`v0.3` / `v1.0` (Planned)**: Production `IngestionPort` / `SchedulerPort` adapters, parallel anomaly diagnosis subgraph (`Subgraph + Send`), pluggable `SKILL.md` ecosystem.

## Project Structure

- `packages/oda-core/` — Shared Pydantic domain models, SPI `Protocol` contracts, Fernet encryption, and multi-dialect `sqlglot` AST guardrails (zero vendor lock-in).
- `packages/oda-hub/` — Control & Context Hub (`YamlFileHubRepository`, `InProcessHubClient`, intent-driven recall, RBAC/SoD release approvals, FastAPI Gateway).
- `packages/oda-agent/` — LangGraph `StateGraph` orchestration kernel, dual-track multi-dialect SQL compilation, staged domain-owner loop, and SQLite runtime persistence (never imports `oda-hub` storage directly).
- `packages/oda-adapters/` — Pluggable SPI adapters (`SqliteQueryAdapter`, `MockMySqlCatalogAdapter`, `MockBIAdapter`, `MockBatchAdapter`, `MockIngestionAdapter`, `JsonlFileTracingAdapter`).
- `data_pool/` — MVP YAML metadata pool (data sources, dual-table catalog, job catalog, metrics, lineage, blacklists, roles) and `drafts/` isolation directory.
- `scripts/` — Local demo warehouse seeder (`seed_demo_warehouse.py`) and interactive CLI (`oda_cli.py`).
- `tests/` — L1 unit, L2 SPI contract, L3 graph & API integration, and L4 real-LLM evals.

## Architecture Documentation

- Complete modular architecture & specs (Chinese, with 11 dark-theme SVGs): [docs/README.md](docs/README.md)
- 12 Golden Acceptance Cases & Testing Pyramid: [docs/specs/mvp-v0.1-golden-cases.md](docs/specs/mvp-v0.1-golden-cases.md)
- AI-Native Engineering Guide: [AGENTS.md](AGENTS.md) | [AGENTS_zh.md](AGENTS_zh.md)
- Contributing & Custom Adapter Guide: [CONTRIBUTING.md](CONTRIBUTING.md)
- Security Policy: [SECURITY.md](SECURITY.md)

## License

Licensed under the [Apache-2.0](LICENSE) License.
