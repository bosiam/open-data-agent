# AGENTS.md — Open Data Agent Harness Map

English | [中文版](AGENTS_zh.md)

> Keep this file **under 100 lines** (a map, not an encyclopedia). Push enforceable rules down into APIs, linters (`pyproject.toml`), and AST tests (`tests/unit/test_architecture_boundaries.py`).

## 1. Repository Map
- `packages/oda-core/` — Shared Pydantic models, SPI `Protocol`s, `SecretCipher`, `SqlglotValidator`. Zero vendor/framework imports.
- `packages/oda-hub/` — Control & Context Hub (`YamlFileHubRepository`, `InProcessHubClient`, FastAPI `app.py`).
- `packages/oda-agent/` — LangGraph `StateGraph`, SQLite runtime store/checkpointer, `BuiltinLangChainRouter`. **NEVER import `oda_hub`.**
- `packages/oda-adapters/` — Concrete SPI adapters (`SqliteQueryAdapter`, mocks, tracing).
- `docs/` — Modular architecture specs (`docs/README.md` indexes `01`–`06`; TODO backlog in `docs/06-mvp-roadmap.md`; golden cases in `docs/specs/mvp-v0.1-golden-cases.md`).
- `docs/engineering/` — Read before editing graph/tests: `nodes-dependency-analysis.md` (15-node state read/write matrix), `mock-strategy-guide.md` (L1–L4 mock redlines), `eval-report.md` (quant eval & `BC-01`–`BC-05`), `harness-changelog.md` (lessons log).
- `features.json` — Structured slice tracker (`todo | passing`). Work on **one slice at a time**.

## 2. Mandatory Commands (Must Pass Before Delivery)
```bash
uv run ruff check .                          # Lint + Security(S) + Complexity(C901<=12)
uv run mypy packages                         # Static type check
uv run pytest -v                             # L1 Unit + Architecture AST + L2 Contract + L3 Integration
uv run python tests/evals/run_live_eval.py   # L4 Live LLM eval (run on agent/prompt/LLM changes)
```

## 3. Non-Negotiable Guardrails
1. **Package Isolation**: `oda-agent` never imports `oda_hub`; `oda-core` never imports vendor/web/graph SDKs.
2. **No Physical Delete**: Never add `@app.delete` routes or allow `DROP/DELETE/TRUNCATE` in read-only SQL.
3. **Zero Secrets in Repo**: Never commit `.env`, API keys, or DB passwords.
4. **2-Strike Reset Rule**: If fixing the same bug fails twice in a row, stop piling patches—`git reset --hard` to the last green commit, diagnose root cause, and retry cleanly.
5. **Compound the Harness**: Every repeat bug or pitfall must be pushed down the verification pyramid (API → Lint/AST → Test) and logged in `docs/engineering/harness-changelog.md`.
6. **Cross-Doc & Bilingual Sync**: Whenever ANY doc (`docs/*.md`, `README*.md`, `AGENTS*.md`, `specs/*.md`) is modified, review all sibling docs for consistency and **automatically sync paired EN/ZH files** (`AGENTS.md` ↔ `AGENTS_zh.md`, `README.md` ↔ `README_en.md`).
7. **Producer → Consumer → Side-Effect Closure**: Whenever adding a state field, recalled metadata item, or `interrupt` type, assert all 3 ends in tests (producer output, downstream consumer / `SpyChatModel` prompt, and next-turn persisted side-effect) and check all 5 consumers (`graph.py`, `prompts/*.md`, `app.py`, `oda_cli.py`, `docs/03`).
8. **Local Review Before Push**: Keep all code and doc edits local after running gates; never `git push` until the human explicitly approves.
9. **Real Entrypoint Smoke + Replacement Cleanup + Immediate README Sync**: Whenever changing CLI/HTTP entrypoints, run a real entrypoint smoke test (do not rely solely on `tmp_path`); when replacing a legacy mechanism, grep and remove all superseded call sites; sync user-facing commands/flags/endpoints into both `README.md` and `README_en.md` in the same change.
10. **Verify Model Fields First & Human-First Docs**: Read `models.py`/class definitions before referencing fields across modules; keep human-facing `README`/`docs` objective and free of AI hype, and render remote badges inside a single `<p><img></p>` row.
11. **LLM Escape Hatches & Scope Fidelity**: Every LLM prompt must include an explicit refusal/unchanged escape hatch (e.g. `CANNOT_ANSWER:`, no context bleeding on new topics) so models never silently drop filters to satisfy output format; downstream summarizers must report only the exact executed SQL scope.
12. **Code for Security, Grounded LLM for Open NL, Adversarial Eval Matrix**: Never pile one-off `if` patches for open-ended natural-language phrasings—enforce security/sanitization in deterministic code, delegate open NL synthesis to grounded prompts (`meta_qa.md`), and capture failure classes systematically in the L4 adversarial eval suite.
13. **Proactively Execute End-to-End Verification**: Whenever the agent can run real CLI/LLM verification itself (including with configured proxy), run it proactively and present the actual output—never offload runnable verification steps to the user.
14. **Positive Allowlist, Fail-Closed Mutation Targets & Error-Code Compatibility**: Enforce SQL/DDL safety via positive AST allowlists (`AllowedStatement`: `SELECT` / `CREATE_TABLE` / `EXPRESSION`), rejecting fallback `exp.Command` nodes and unapproved statements while preserving existing semantic violation codes (`NO_DELETE_VIOLATION` / `READONLY_VIOLATION`); any write/DDL target whose OLAP source is not uniquely resolved must fail closed (never silently fall back to demo `sqlite`).

## 4. Zero-Manual-Code-Review Delivery Loop
1. **Slice & Contract**: Propose 1 vertical slice + 3–5 executable assertions (including >=1 negative safety assertion) for human sign-off.
2. **Red-First TDD**: Write failing tests first.
3. **Expand Test Scope by Change Type**:
   - New SPI adapter → add to L2 `tests/contract/`.
   - New security/dialect/policy rule → add L1 unit + L3 negative `GC-XX` + L4 live check.
   - New feature/node/API → add L1 + L2 (if new Port) + L3 `GC-XX` (update `docs/specs/`) + L4 live eval case.
4. **4 Hard Gates + Independent Reviewer**: Pass all 4 gates in §2 (① `ruff` security & complexity, ② `mypy` strict types, ③ `pytest` L1/L2/L3 + AST architecture boundaries, ④ L4 live LLM eval) and have a read-only Reviewer audit `git diff` (check no hardcoded test gaming, no weakened assertions, test scope expanded).
5. **Deliver Proof Bundle**: Report only: (a) slice goal, (b) test scope delta, (c) all gate results, (d) Reviewer verdict, (e) live run output/GIF, and (f) `harness-changelog.md` + `features.json` updates. Commit message must explain **Why**, not just **What**.
