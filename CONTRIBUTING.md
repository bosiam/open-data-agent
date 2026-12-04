# Contributing to Open Data Agent

Thank you for your interest in contributing to `open-data-agent`!

## Architectural Guardrails (Must Follow)

1. **Package Isolation**: `oda-agent` must **never** directly import `oda-hub` storage/ORM modules. All control-plane communication goes through `HubClient`.
2. **Vendor Neutrality**: `oda-core` and `oda-agent` must never import vendor-specific SDKs (e.g., ClickHouse, Superset, SeaTunnel, DolphinScheduler). Put all concrete integrations under `packages/oda-adapters/`.
3. **No Physical Delete**: Never add physical `DELETE` endpoints or allow `DROP`/`DELETE`/`TRUNCATE` in read-only query sandboxes. Use soft status transitions (`disabled` / `offline` / `archived`).
4. **No Hardcoded Secrets**: Never commit real API keys or database credentials. Use `.env` (gitignored) or `ODA_MASTER_KEY` encryption.

## Writing a Custom SPI Adapter

All external integrations implement a Python `Protocol` defined in `oda_core.ports`:

```python
from oda_core.ports import QueryPort
from oda_core.models import QueryExplainResult, QueryExecutionResult


class MyCustomQueryAdapter:
    async def explain_sql(self, sql: str, dialect: str) -> QueryExplainResult: ...

    async def execute_readonly(
        self, sql: str, dialect: str, limit: int = 100
    ) -> QueryExecutionResult: ...
```

Add contract tests in `tests/contract/` to ensure your adapter matches the standard behavior.

## Running Checks Locally

```bash
uv run pytest
uv run ruff check .
```
