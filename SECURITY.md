# Security Policy

## Reporting a Vulnerability

Because `open-data-agent` generates and validates SQL, connects to enterprise data warehouses, and stores encrypted provider credentials, we take security seriously.

**Please do NOT report security vulnerabilities via public GitHub issues.**

Instead, report them privately to the maintainers via GitHub Security Advisories or email, including:
- Affected package (`oda-core`, `oda-hub`, `oda-agent`, `oda-adapters`)
- Reproduction steps or proof-of-concept SQL/payload
- Potential impact (e.g., SQL guardrail bypass, credential leakage, RBAC/SoD bypass)

## Built-in Security Commitments

- **No Physical Delete**: Destructive SQL (`DROP`, `DELETE`, `TRUNCATE`, `ALTER ... DROP`) is blocked at the AST layer.
- **OLTP Protection**: `oltp_business` data sources default to `allow_direct_query = false`.
- **Credential Encryption**: Database passwords and LLM API keys are encrypted at rest via `ODA_MASTER_KEY` or referenced via `env://` / `vault://`, and redacted before LLM prompts or trace export.
