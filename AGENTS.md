# AGENTS.md — Open Data Agent Harness Map

English | [中文版](AGENTS_zh.md)

> Keep this file **under 60 lines** (a map, not an encyclopedia). Enforceable rules live in APIs, `pyproject.toml`, `scripts/checks/`, and AST tests (`tests/unit/test_architecture_boundaries.py`, `test_state_machine_doc_sync.py`, `test_asset_mutation_unit.py`).

## 1. Repository Map
- `packages/oda-core/` — Shared Pydantic models, SPI `Protocol`s, `SecretCipher`, `SqlglotValidator`, `DefaultPolicyEngine`. Zero vendor/framework imports.
- `packages/oda-hub/` — Control & Context Hub (`YamlFileHubRepository`, `InProcessHubClient`, FastAPI `app.py`).
- `packages/oda-agent/` — LangGraph `StateGraph`, SQLite runtime store/checkpointer, `BuiltinLangChainRouter`. **NEVER import `oda_hub`.**
- `packages/oda-adapters/` — Concrete SPI adapters (`SqliteQueryAdapter`, mocks, tracing).
- `docs/` — Modular architecture specs (`docs/README.md` indexes `01`–`06`; single roadmap source of truth: `docs/06-mvp-roadmap.md`; golden cases: `docs/specs/mvp-v0.1-golden-cases.md`).
- `docs/engineering/` — Read before editing graph/tests: `nodes-dependency-analysis.md`, `mock-strategy-guide.md`, `eval-report.md`, `harness-changelog.md`, `commit-retrospective-and-paradigm-audit.md`.

## 2. Mandatory Commands
```bash
uv run ruff check .                          # Lint + Security(S) + Complexity(C901<=12)
uv run mypy packages                         # Static type check
uv run pytest -v                             # L1 Unit + AST/File-Size/Doc-Sync + L2 Contract + L3 Integration
uv run python scripts/checks/run_all.py      # Custom repo/commit checks (supports --full locally)
uv run python tests/evals/run_live_eval.py   # L4 Live LLM eval (pre-release / agent & prompt changes, local)
```

## 3. Project-Specific Guardrails (7 High-Leverage Rules)
1. **Package Isolation & File Ceiling**: `oda-agent` never imports `oda_hub`; `oda-core` never imports vendor/web/graph SDKs; `packages/**/*.py` stays within the AST-enforced line ceiling (default 700 lines; `graph.py` assembly shell ≤ 300 lines; B-class offline regexes isolated in `offline_fallback.py`).
2. **No Physical Delete**: Never register `@app.delete` routes or allow `DROP/DELETE/TRUNCATE` in read-only SQL.
3. **Zero Secrets in Repo**: Never commit `.env`, API keys, or plaintext DB passwords.
4. **Positive AST Allowlist & Fail-Closed Mutation Targets**: Validate SQL/DDL via positive `AllowedStatement` allowlists (`SELECT` / `CREATE_TABLE` / `EXPRESSION`), rejecting `exp.Command` while preserving semantic codes (`NO_DELETE_VIOLATION` / `READONLY_VIOLATION`); any write/DDL target whose OLAP source is not uniquely resolved must fail closed (never silently fall back to demo `sqlite`).
5. **Producer → Consumer → Side-Effect Closure**: Any new `AgentState` field, recalled metadata item, or `interrupt` type must be asserted across all 3 ends (producer, downstream consumer / `SpyChatModel` prompt, next-turn persisted side-effect) and audited across `graph.py`, `prompts/*.md`, `app.py`, `oda_cli.py`, and `docs/03`.
6. **Single Source of Truth & Bilingual Sync**: Track roadmap progress ONLY in `docs/06-mvp-roadmap.md` (do not reintroduce dual trackers or volatile hardcoded test counts in `README*`/`docs`); keep paired EN/ZH files (`AGENTS.md` ↔ `AGENTS_zh.md`, `README.md` ↔ `README_en.md`) in sync.
7. **Spec-First, Single-Purpose Commits & Dual Verification**: Write a 1-page Spec before adding `IntentType`, `Port`/schema, or touching ≥ 3 graph nodes; keep each commit single-purpose (`feat` / `refactor` / `docs` / `chore` separated, regular feature commits ≤ 400 core lines) with a `Why:` body; pair offline `SpyChatModel` CI tests with local real CLI/LLM smoke tests before release.
