# Open Data Agent (`open-data-agent`)

[中文文档](README.md) | English

> An open-source, vendor-neutral **Enterprise Data Agent Platform** built on **LangGraph deterministic state machines**, a **Dual-Plane (Control Hub + Execution Skills/SPI)** architecture, and **Zero-Friction Local Quickstart** (no vector DB or JVM required for MVP).

![Open Data Agent Live Verification](docs/assets/demo-verification.gif)

## Core Highlights

- **Dual-Plane Architecture (Control Hub + Execution SPI)**:
  - **Control & Context Plane (`oda-hub`)**: Unified registry for data sources (`oltp_business` / `olap_warehouse` / `uploaded_file`), dual-table catalog mirrors & business overlays, static job catalog (`jobs.yaml`), metrics, lineage, blacklists, LLM routing, and domain-owner release approvals.
  - **Data & Execution Plane (`Skills → SPI Adapters`)**: Agent invokes `query_skill`, `ingestion_skill`, `batch_job_skill`, `stream_job_skill`, and `bi_skill` backed by pluggable SPI adapters (`oda-adapters`), reporting execution results and lineage back to `oda-hub`.
- **Modular Monolith (`oda-core`, `oda-hub`, `oda-agent`, `oda-adapters`)**: `oda-agent` never imports `oda-hub` storage directly; switches seamlessly between `InProcessHubClient` (MVP single process) and `HttpHubClient` (split deployment).
- **Adaptive 3-Path SOP + Staged Domain-Owner Approval Loop**:
  - **Path A (Zero-Gate Fast Path)**: Supports `sql_only` (0 DB calls, validated SQL only), read-only sandbox queries, **inline ECharts `chart_spec` without external BI**, and private BI drafts.
  - **Path B / C (Configurable `staged` / `bundled` Approvals)**: In `staged` mode, advances sequentially across domain owners (`metric_owner` → `data_eng_owner` → `bi_owner`) with Fail-Fast rejection and auto-execution on final commit; enforces configurable SoD (`approver != applicant`), plaintext secret redaction, OLTP protection, and **No Physical Delete**.
- **Intent-Driven Recall, Dual-Track Multi-Dialect SQL & 3-Tier Retrieval Evolution**: Deterministic `SemanticPort` compilation for standard metrics + LLM/Dialect Hints for ad-hoc/DDL/ETL; Level 0 (BM25 + aliases, zero vector DB) → Level 1 (`pgvector` + BM25) → Level 2 (Qdrant/Milvus + Rerank) with zero LangGraph node changes.
- **Multi-Provider LLM & Full Observability**: Supports **Gemini**, OpenAI, DashScope, DeepSeek, Ollama/vLLM via `langchain-core` + `langchain-openai`, with per-step tracing ready for **Langfuse** / OpenTelemetry.

## 3-Minute Quickstart

```bash
cd open-data-agent
cp .env.example .env
# Fill in GEMINI_API_KEY (default: gemini-3.5-flash-lite), OPENAI_API_KEY, DASHSCOPE_API_KEY, or OLLAMA_BASE_URL

# 1. Run deterministic L1/L2/L3 test suite (40 tests, 0 LLM tokens)
uv sync --dev
uv run pytest -v

# 2. Start interactive CLI chat (auto-seeds local demo_warehouse.db)
uv run python scripts/oda_cli.py chat --provider gemini

# 3. Or launch FastAPI Gateway + Swagger UI (http://127.0.0.1:8000/docs)
uv run --with uvicorn python scripts/oda_cli.py serve --provider gemini

# 4. Run L4 live Gemini evaluation suite (8 open-ended/i18n/multi-turn/security cases)
uv run python tests/evals/run_live_eval.py
```

## Verification Results

| Test Layer | Scope | Result |
|---|---|---|
| **L1 Unit** | Fernet encryption & masking, No-Delete SQL AST, Blacklist, MySQL→ClickHouse DDL mapping, AST architecture boundaries | ✅ **9/9 PASSED** (0 tokens) |
| **L2 SPI Contract** | `YamlFileHubRepository` dual-table isolation & `drift_warning`, No-Delete, SoD, `QueryPort`, `IngestionPort` | ✅ **7/7 PASSED** (0 tokens) |
| **L3 Graph & API** | All **12 Golden Cases (`GC-01`–`GC-12`)** + MySQL→CK ingestion + `sql_only` + staged domain-owner loop + inline ECharts + FastAPI Gateway | ✅ **24/24 PASSED** (0 tokens) |
| **L4 Live LLM Eval** | Live **`gemini-3.5-flash-lite`**: open-ended CN/EN queries, metric-filtered details, multi-turn follow-up, guardrails, SoD | ✅ **8/8 PASSED** |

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
