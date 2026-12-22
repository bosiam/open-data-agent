# Open Data Agent (`open-data-agent`)

[中文文档](README.md) | English

<p>
  <img src="https://img.shields.io/badge/L1--L3%20Tests-82%2F82%20PASSED-2ea44f?style=flat" alt="Tests" />
  <img src="https://img.shields.io/badge/Quant%20Eval-15%2F15%20%28100%25%29-2ea44f?style=flat" alt="Quant Eval" />
  <img src="https://img.shields.io/badge/Live%20Gemini%20Eval-8%2F8%20PASSED-0969da?style=flat" alt="Live Gemini Eval" />
  <img src="https://img.shields.io/badge/Blacklist%20Leak-0%25-2ea44f?style=flat" alt="Security" />
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776ab?style=flat" alt="Python" />
  <img src="https://img.shields.io/badge/License-Apache--2.0-blue?style=flat" alt="License" />
</p>

> **An open-source, production-governed Enterprise Data Agent Platform** — built to eliminate the 5 failure modes of naive Text-to-SQL demos: **metric drift, heavy queries on restricted OLTP sources, PII/secret leakage, ungoverned asset mutations, and black-box debugging**.
> Powered by a **deterministic LangGraph state machine** and **Control Plane (`oda-hub`) / Execution Plane (Skills → SPI Adapters) decoupling**, with a lightweight pure-Python core that runs locally in 3 minutes.

---

## Production Design: Solving 5 Core Enterprise Data Agent Challenges

| Challenge | Limitation of Pure-LLM Approaches | Open Data Agent Architecture |
|---|---|---|
| **Metric Consistency** | Free-form SQL generation causes metric drift across turns | **Dual-Track SQL**: deterministic compilation for standard metrics (0 hallucination) + `tier_sql` with dialect hints & L1 AST guardrails for ad-hoc/DDL/ETL |
| **Security Boundaries** | Soft prompt instructions cannot prevent destructive, PII, or runaway full-scan queries | **3-Stage Declarative Policy Engine** (`governance_rules.yaml` + `PolicyEnginePort`): global ceiling short-circuit → table/source pre-check (`specific_wins` quotas, `tighten_only` blacklists) → post-AST guardrails (No-Delete, no `SELECT *`, no cartesian joins, LIMIT auto-rewrite, 1x `FEEDBACK_RETRY`) |
| **Asset Governance** | Direct writes or missing domain-owner separation of duties | **Staged Domain-Owner Loop (Fail-Fast + SoD)**: `metric_owner → data_eng_owner → bi_owner`; upstream rejection stops downstream waste |
| **Observability** | Opaque execution; hard to inspect routing, latency, or failures | **Full-Path Node Tracing**: per-turn `[Trace <id>]` path & latency, in-chat `/trace` timeline, zero-intrusion **Langfuse** callback hook |
| **Eval & Regression** | Ad-hoc manual checks without quantitative benchmarks | **4-Layer Test Pyramid**: 82 deterministic 0-token tests (full-path trajectories + policy gates + state-machine doc-sync gate + AST package boundaries + cross-domain generalization) + 15 quantitative evals + `BC-01`–`BC-05` closure |

---

## Live Demos

### 1. Quantitative Agent & Skill Eval (Recall@K / Accuracy / Badcase Log) + stdio MCP

![Agent & Skill Quantitative Eval and MCP Demo](docs/assets/demo-quant-eval.gif)

### 2. Safe MySQL → ClickHouse Ingestion (Secret Redaction / L4 Strip) + Staged Approval Loop

![Safe Ingestion and Staged Domain-Owner Loop Demo](docs/assets/demo-ingestion-and-staged.gif)

### 3. Full-Path Execution Timeline (CLI `/trace` & `GET /api/admin/traces`)

```text
You> 看一下现在有哪些指标
  [Trace trace_2233253b09] intake -> query_enhance -> context_match -> deliver_meta_qa -> archive_memory (558.2 ms)

You> /trace
Trace: trace_2233253b09 | Session: cli_69eb0aba | Steps: 5 | Total: 558.2 ms
----------------------------------------------------------------------------
   1. [OK   ] intake               (  93.0 ms) | intent=meta_qa sql_only=False inline_chart=False
   2. [OK   ] query_enhance        (  11.2 ms) | canonical=看一下现在有哪些指标
   3. [OK   ] context_match        ( 358.6 ms) | metrics=3 tables=3 lineage=3
   4. [OK   ] deliver_meta_qa      (   0.1 ms) | meta_qa metrics=3 tables=3 sources=3
   5. [OK   ] archive_memory       (  95.4 ms) | ok
```

<details>
<summary>▶ More Demo: End-to-End Interactive Querying &amp; Live Gemini Verification</summary>

![Open Data Agent Live Verification Demo](docs/assets/demo-verification.gif)

</details>

---

## Architecture & Four Execution Lanes

### Overall Architecture: Dual-Plane Decoupling (Modular Monolith → Zero-Code-Change Split)

![Open Data Agent Architecture](docs/assets/architecture.svg)

### Execution Flow: 4 Standard Lanes (Lane 0–3) + Fail-Fast Staged Approvals

- **Lane 0 (`CHITCHAT`)**: `intake → deliver_chitchat → archive_memory` (0 catalog / 0 DB calls)
- **Lane 1 (`META_QA`)**: `intake → query_enhance → context_match → deliver_meta_qa → archive_memory` (sanitized metrics/tables/sources/lineage/jobs inventory, 0 SQL)
- **Lane 2 (Path A Read-Only Analytics)**: Standard queries, **inline ECharts without external BI**, and **Spark/Flink/Hive/ClickHouse `sql_only` delivery** (0 approvals)
- **Lane 3 (Path B/C Governed Writes)**: Metrics, DDL/ETL jobs, and public BI dashboards routed through staged domain-owner approvals (`staged` / `bundled`) with auto-execution on commit

```mermaid
flowchart TD
    START(["START"]) --> intake["1. intake (Secret Guard + tier_fast Intent)"]
    intake -->|blocked| blocked_refusal["14. blocked_refusal (0 DB Hard Block)"]
    intake -->|chitchat / anomaly| deliver_chitchat["2. deliver_chitchat (Lane 0)"]
    intake -->|continue| query_enhance["3. query_enhance (Rewrite + Gate 1 Global Ceiling)"]
    deliver_chitchat --> archive_memory["15. archive_memory (SQLite Persist)"]
    query_enhance -->|Gate 1 blocked| blocked_refusal
    query_enhance -->|clarify| clarify["4. clarify (Human interrupt)"]
    query_enhance -->|match| context_match["5. context_match (RRF Recall + Blacklist Strip)"]
    clarify --> context_match
    context_match -->|blocked| blocked_refusal
    context_match -->|meta_qa| deliver_meta_qa["6. deliver_meta_qa (Lane 1 Meta Q&A)"]
    context_match -->|check| complexity_check["7. complexity_check (Gate 2 Table Policy + Routing)"]
    deliver_meta_qa --> archive_memory
    complexity_check -->|Gate 2 blocked| blocked_refusal
    complexity_check -->|draft| compile_or_draft["8. compile_or_draft (Dual-Track SQL / Drafts)"]
    compile_or_draft --> guardrails["9. guardrails (Gate 3 Declarative AST Policy)"]
    guardrails -->|blocked| blocked_refusal
    guardrails -.->|FEEDBACK_RETRY <=1| compile_or_draft
    guardrails -->|sql_only / dialect| deliver_sql_only["10. deliver_sql_only (Lane 2)"]
    guardrails -->|execute| execute_and_deliver["11. execute_and_deliver (Sandbox + ECharts)"]
    guardrails -->|Path B/C| release_gate["12. release_gate (Domain Owner + SoD)"]
    release_gate -->|approve| atomic_commit["13. atomic_commit (Atomic Commit)"]
    release_gate -.->|reject / revise| compile_or_draft
    release_gate -->|cancel| archive_memory
    atomic_commit -.->|next_stage| compile_or_draft
    atomic_commit -->|execute| execute_and_deliver
    atomic_commit -->|archive| archive_memory
    deliver_sql_only --> archive_memory
    execute_and_deliver --> archive_memory
    blocked_refusal --> archive_memory
    archive_memory --> END(["END"])
```

---

## Key Engineering Trade-offs & Closed-Loop Badcases

| Engineering Challenge / Badcase | Root Cause | Decision & Automated Gate |
|---|---|---|
| **Avoid heavy vector DB lock-in for MVP** | External vector DBs raise onboarding friction, while pure keywords miss semantics | Built-in **in-memory Vector + BM25 RRF hybrid retriever** (`HybridRrfRetriever`) with pluggable `VectorIndexPort` SPI (`pgvector` / Qdrant / Milvus) |
| **Keep orchestration kernel domain-agnostic** | Rapid prototyping leaks demo table names and enum literals into agent code | Extracted `compiler.py` + versioned `prompts/*.md`, enforced by L1 **AST anti-hardcoding** and **`IntentType` route-coverage** gates |
| **`BC-01` Plaintext secret persisted to memory** | Blocked turn still archived raw `raw_query` into SQLite `task_messages` | Redact `raw_query=[REDACTED_PLAINTEXT_SECRET]` at `intake` + L3 SQLite persistence assertion |
| **`BC-02`–`BC-04` State-machine edge cases** | Over-broad empty-SQL exemption, duplicate BI draft overwrite, stale API status | Locked down via regression tests and 8 exact node-trajectory assertions ([eval-report.md](docs/engineering/eval-report.md)) |

---

## 3-Minute Quickstart

### A. 1-Minute Offline Verification (0 API Keys, 0 Tokens)

```bash
cd open-data-agent
uv sync --dev

# 1. Run 82 deterministic L1/L2/L3 tests (12 Golden Cases, policy gates, state-machine doc-sync gate, trajectories, AST gates)
uv run pytest -q

# 2. Run 15 quantitative Agent & Skill evals and generate the Badcase report
uv run python tests/evals/run_quant_eval.py --write-report docs/engineering/eval-report.md
```

### B. Interactive Usage (CLI + `/trace` + MCP + FastAPI)

```bash
cp .env.example .env
# Fill in GEMINI_API_KEY (or OPENAI / DASHSCOPE / DEEPSEEK / OLLAMA), optional HTTP_PROXY

# 3. Start interactive CLI (prints [Trace <id>] per turn; supports /trace, /releases, /approve, /reject)
uv run python scripts/oda_cli.py chat --provider gemini
# Behind a proxy: uv run python scripts/oda_cli.py chat --provider gemini --proxy http://127.0.0.1:7897

# 4. Query human-readable execution timelines offline
uv run python scripts/oda_cli.py trace --last 30

# 5. Launch stdio MCP Server (connect Claude Code / Codex / Cursor directly to catalog & skills)
uv run python scripts/oda_mcp_server.py

# 6. Launch FastAPI Gateway + Swagger UI (http://127.0.0.1:8000/docs, includes GET /api/admin/traces)
uv run --with uvicorn python scripts/oda_cli.py serve --provider gemini

# 7. (Optional) Enable lightweight local Arize Phoenix tracing (OTLP/HTTP, http://localhost:6006)
uv sync --extra observability && PHOENIX_ENABLE_AUTH=false uvx --from arize-phoenix phoenix serve
# Set PHOENIX_COLLECTOR_ENDPOINT=http://localhost:6006/v1/traces in .env to auto-export spans
```

---

## Verification Baseline

| Test Layer | Scope | Reproducible Command |
|---|---|---|
| **L1 Unit** | Fernet encryption & masking, No-Delete SQL AST + positive statement allowlist (`SELECT` / `CREATE_TABLE` / `EXPRESSION` + `ColumnDef` sensitive columns), Blacklist, MySQL→CK DDL, per-tier model routing, prompt templates, behavioral `IntentType` routing, `SpyChatModel` (`tier_fast` JSON, `meta_qa`, `chitchat` & `CANNOT_ANSWER`), default catalog & engine-dialect guard, declarative policy engine, cross-domain logistics generalization, state-machine doc-sync, file-size ceiling & AST regex allowlist gates | `uv run pytest tests/unit -q` (0 tokens) |
| **L2 SPI Contract** | `YamlFileHubRepository` dual-table isolation & `drift_warning`, No-Delete, insert-only idempotent metric promotion, SoD, `HybridRrfRetriever` (Vector+BM25 RRF), `SkillRegistryPort`, `OdaMcpServer` | `uv run pytest tests/contract -q` (0 tokens) |
| **L3 Graph & API** | All **12 Golden Cases (`GC-01`–`GC-12`)** (with full-path trajectories & 7-day `SUM(dau)` numeric assertions) + `META_QA` / `CHITCHAT` + `METRIC_CREATE` / `TABLE_CREATE` approval flows & OLTP DDL block + MySQL→CK + Spark/Flink/Hive `sql_only` + staged loop + inline ECharts + FastAPI `/api/admin/traces` | `uv run pytest tests/integration -q` (0 tokens) |
| **Quantitative Eval** | `Context Recall@K` (100%, 0 leaks), SQL/Route Accuracy (100%), Guardrail Recall (100%), Skill Routing (100%) + Badcase Log ([eval-report.md](docs/engineering/eval-report.md)) | `uv run python tests/evals/run_quant_eval.py` (0 tokens) |
| **L4 Live LLM Eval** | Live **`gemini-3.5-flash-lite`**: open-ended CN/EN queries, metric-filtered details, multi-turn follow-up, guardrails, SoD | `uv run python tests/evals/run_live_eval.py` |

---

## Roadmap

- **`v0.1` (Completed)**: 4-package modular monolith, YAML pool + SQLite runtime, LangGraph orchestration, multi-dialect `sqlglot` guardrails, interactive CLI & FastAPI Gateway.
- **`v0.2` (In Progress)**: Completed full-path tracing, Vector + BM25 RRF hybrid retrieval, MySQL→ClickHouse ingestion, `sql_only`, staged domain approvals, `META_QA`/`CHITCHAT`, **3-stage declarative governance policy engine (`governance_rules.yaml` + `PolicyEnginePort`)**, and **direct asset mutation (`METRIC_CREATE` / `TABLE_CREATE`), positive AST `AllowedStatement` allowlist & business regex retirement**; next: **domain knowledge base, conformed dimension dictionary, AST semantic SQL compiler**, and Web UI inline chart rendering ([06-mvp-roadmap.md](docs/06-mvp-roadmap.md)).
- **`v0.3` / `v1.0` (Planned)**: Production external adapters, parallel anomaly diagnosis subgraph (`Subgraph + Send`), `SqlAlchemyHubRepository` (Postgres) + Web Admin Console.

## Project Structure

- `packages/oda-core/`: domain models, SPI protocols, Fernet encryption, multi-dialect `sqlglot` AST guardrails
- `packages/oda-hub/`: metadata pool, hybrid retriever, RBAC/SoD approvals, FastAPI Gateway
- `packages/oda-agent/`: LangGraph orchestration kernel, prompt templates, SQL compiler, SQLite runtime store
- `packages/oda-adapters/`: pluggable external adapters (warehouse, catalog, BI, ingestion, tracing)
- `skills/` & `scripts/`: reusable domain skills ([sql-quality-review](skills/sql-quality-review/SKILL.md), [metric-reconciliation](skills/metric-reconciliation/SKILL.md)), interactive CLI (`oda_cli.py`), and stdio MCP server (`oda_mcp_server.py`)

## Documentation & License

- System Architecture & Design Docs: [docs/README.md](docs/README.md)
- Golden Acceptance Cases & Quantitative Eval: [docs/specs/mvp-v0.1-golden-cases.md](docs/specs/mvp-v0.1-golden-cases.md) | [docs/engineering/eval-report.md](docs/engineering/eval-report.md)
- Engineering Changelog: [docs/engineering/harness-changelog.md](docs/engineering/harness-changelog.md)
- Repository Conventions (for AI coding tools): [AGENTS.md](AGENTS.md) | [AGENTS_zh.md](AGENTS_zh.md)
- Contributing, Security & License: [CONTRIBUTING.md](CONTRIBUTING.md) | [SECURITY.md](SECURITY.md) | [Apache-2.0](LICENSE)
