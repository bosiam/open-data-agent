"""Security primitives: Fernet secret encryption, redaction, and multi-dialect SqlglotValidator."""

from __future__ import annotations

import fnmatch
import os

import sqlglot
from cryptography.fernet import Fernet
from sqlglot import exp

from oda_core.models import AllowedStatement, BlacklistRule, ColumnMeta, SqlValidationResult


class SecretCipher:
    """Encrypt/decrypt credentials using ODA_MASTER_KEY; never store plaintext keys in DB."""

    def __init__(self, master_key: str | None = None) -> None:
        key = master_key or os.getenv("ODA_MASTER_KEY", "")
        if not key or key.startswith("replace-with"):
            raise ValueError("A valid Fernet ODA_MASTER_KEY is required.")
        self._fernet = Fernet(key.encode("utf-8"))

    @staticmethod
    def generate_master_key() -> str:
        return Fernet.generate_key().decode("utf-8")

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def decrypt(self, ciphertext: str) -> str:
        return self._fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")

    @staticmethod
    def mask_secret(secret: str) -> str:
        if len(secret) <= 6:
            return "****"
        return f"{secret[:3]}****{secret[-4:]}"

    @staticmethod
    def resolve_secret_ref(secret_ref: str) -> str | None:
        if secret_ref.startswith("env://"):
            return os.getenv(secret_ref.removeprefix("env://"))
        raise ValueError(f"Unsupported secret_ref scheme: {secret_ref}")


def _matches_pattern(value: str, pattern: str) -> bool:
    return fnmatch.fnmatch(value.lower(), pattern.lower())


_MYSQL_TO_CK_TYPES: dict[str, str] = {
    "BIGINT": "Int64",
    "INT": "Int32",
    "INTEGER": "Int32",
    "SMALLINT": "Int16",
    "TINYINT": "Int8",
    "VARCHAR": "String",
    "CHAR": "String",
    "TEXT": "String",
    "DECIMAL": "Decimal(18, 2)",
    "DOUBLE": "Float64",
    "FLOAT": "Float32",
    "DATETIME": "DateTime",
    "TIMESTAMP": "DateTime",
    "DATE": "Date",
}


def map_mysql_to_clickhouse_ddl(
    target_table: str,
    columns: list[ColumnMeta],
    blacklists: list[BlacklistRule] | None = None,
) -> tuple[str, list[ColumnMeta], list[str]]:
    """Map MySQL columns to ClickHouse MergeTree DDL while stripping L3/L4 blacklisted columns."""
    rules = [r for r in (blacklists or []) if r.target_type == "column"]
    safe_columns: list[ColumnMeta] = []
    stripped: list[str] = []

    for col in columns:
        if any(
            _matches_pattern(f"*.{col.name}", r.target_pattern)
            or _matches_pattern(f"{target_table}.{col.name}", r.target_pattern)
            for r in rules
        ):
            stripped.append(col.name)
            continue
        base_type = col.data_type.split("(")[0].strip().upper()
        ck_type = _MYSQL_TO_CK_TYPES.get(base_type, "String")
        safe_columns.append(
            ColumnMeta(
                name=col.name,
                data_type=ck_type,
                comment=col.comment,
                nullable=col.nullable,
            )
        )

    if not safe_columns:
        raise ValueError(f"All columns of {target_table} were stripped by blacklist rules.")

    col_defs = ", ".join(f"{c.name} {c.data_type}" for c in safe_columns)
    order_key = safe_columns[0].name if safe_columns else "id"
    ddl = (
        f"CREATE TABLE IF NOT EXISTS {target_table} ({col_defs}) "
        f"ENGINE = MergeTree() ORDER BY ({order_key})"
    )
    return ddl, safe_columns, stripped


_SQLGLOT_DIALECT_MAP: dict[str, str] = {
    "flink": "hive",
}


def _to_sqlglot_dialect(dialect: str) -> str:
    return _SQLGLOT_DIALECT_MAP.get(dialect.lower(), dialect.lower())


class SqlglotValidator:
    """L1 built-in multi-dialect SQL AST guardrail validator (No-Delete + Blacklist + LIMIT)."""

    def transpile(self, sql: str, read_dialect: str, write_dialect: str) -> str:
        transpiled = sqlglot.transpile(sql, read=read_dialect, write=write_dialect)
        return transpiled[0] if transpiled else sql

    @staticmethod
    def _is_valid_create_table(stmt: exp.Expr) -> bool:
        if not isinstance(stmt, exp.Create):
            return False
        kind = str(stmt.args.get("kind") or "").upper()
        if kind != "TABLE":
            return False
        return not isinstance(stmt.expression, (exp.Select, exp.SetOperation, exp.Subquery))

    @staticmethod
    def _is_valid_expression(stmt: exp.Expr) -> bool:
        disallowed_roots = (
            exp.Create,
            exp.Alter,
            exp.Command,
            exp.Drop,
            exp.Delete,
            exp.TruncateTable,
            exp.Update,
            exp.Insert,
            exp.Merge,
            exp.Select,
            exp.SetOperation,
            exp.Values,
        )
        if isinstance(stmt, disallowed_roots):
            return False
        return not any(
            isinstance(node, (exp.Create, exp.Alter, exp.Command, exp.Merge))
            for node in stmt.walk()
        )

    def _check_statement_allowlist(
        self,
        stmt: exp.Expr,
        allowed: frozenset[AllowedStatement],
        violations: list[str],
    ) -> None:
        if AllowedStatement.SELECT in allowed and isinstance(
            stmt, (exp.Select, exp.SetOperation, exp.Subquery)
        ):
            if any(
                isinstance(node, (exp.Create, exp.Alter, exp.Command, exp.Merge))
                for node in stmt.walk()
            ):
                violations.append("STATEMENT_NOT_ALLOWED: nested write/DDL/command is forbidden")
            return
        if AllowedStatement.CREATE_TABLE in allowed and self._is_valid_create_table(stmt):
            return
        if AllowedStatement.EXPRESSION in allowed and self._is_valid_expression(stmt):
            return
        if isinstance(stmt, exp.Create) and AllowedStatement.CREATE_TABLE not in allowed:
            violations.append("READONLY_VIOLATION: CREATE is not allowed in read-only mode")
            return
        stmt_type = type(stmt).__name__.upper()
        violations.append(
            f"STATEMENT_NOT_ALLOWED: {stmt_type} is not permitted by allowlist "
            f"{sorted(a.value for a in allowed)}"
        )

    @staticmethod
    def _collect_stmt_references(
        stmt: exp.Expr,
        referenced_tables: list[str],
        referenced_columns: list[str],
    ) -> None:
        for tbl in stmt.find_all(exp.Table):
            full_name = ".".join(p for p in (tbl.catalog, tbl.db, tbl.name) if p)
            if full_name and full_name not in referenced_tables:
                referenced_tables.append(full_name)

        for col in stmt.find_all(exp.Column):
            col_full = f"{col.table}.{col.name}" if col.table else col.name
            if col_full and col_full not in referenced_columns:
                referenced_columns.append(col_full)

        for col_def in stmt.find_all(exp.ColumnDef):
            if col_def.name and col_def.name not in referenced_columns:
                referenced_columns.append(col_def.name)

    def _check_statement_safety(
        self,
        stmt: exp.Expr,
        dialect: str,
        allow_ddl: bool,
        allowed: frozenset[AllowedStatement] | None,
        violations: list[str],
        referenced_tables: list[str],
        referenced_columns: list[str],
    ) -> None:
        before = len(violations)
        for node in stmt.walk():
            if isinstance(node, exp.Drop):
                violations.append("NO_DELETE_VIOLATION: DROP statement is forbidden")
            elif isinstance(node, exp.Delete):
                violations.append("NO_DELETE_VIOLATION: DELETE statement is forbidden")
            elif isinstance(node, exp.TruncateTable):
                violations.append("NO_DELETE_VIOLATION: TRUNCATE statement is forbidden")
            elif isinstance(node, exp.Alter) and "DROP" in node.sql(dialect=dialect).upper():
                violations.append("NO_DELETE_VIOLATION: ALTER ... DROP is forbidden")
            elif isinstance(node, (exp.Update, exp.Insert)):
                stmt_type = type(node).__name__.upper()
                violations.append(
                    f"READONLY_VIOLATION: {stmt_type} is not allowed in read-only mode"
                )
            elif not allow_ddl and allowed is None and isinstance(node, exp.Create):
                violations.append("READONLY_VIOLATION: CREATE is not allowed in read-only mode")

        if allowed is not None and len(violations) == before:
            self._check_statement_allowlist(stmt, allowed, violations)

        self._collect_stmt_references(stmt, referenced_tables, referenced_columns)

    @staticmethod
    def _check_blacklists(
        blacklists: list[BlacklistRule],
        referenced_tables: list[str],
        referenced_columns: list[str],
        violations: list[str],
    ) -> None:
        for rule in blacklists:
            if rule.target_type == "table":
                for tbl_name in referenced_tables:
                    if _matches_pattern(tbl_name, rule.target_pattern):
                        violations.append(
                            f"BLACKLIST_TABLE_VIOLATION: {tbl_name} matches {rule.target_pattern}"
                        )
            elif rule.target_type == "column":
                for col_name in referenced_columns:
                    bare_col = col_name.split(".")[-1]
                    if _matches_pattern(col_name, rule.target_pattern) or _matches_pattern(
                        f"*.{bare_col}", rule.target_pattern
                    ):
                        violations.append(
                            f"SENSITIVE_COLUMN_VIOLATION ({rule.action}): "
                            f"{col_name} matches {rule.target_pattern}"
                        )

    def validate_safe(
        self,
        sql: str,
        dialect: str = "sqlite",
        blacklists: list[BlacklistRule] | None = None,
        allow_ddl: bool = False,
        default_limit: int | None = 100,
        allowed_statements: frozenset[AllowedStatement] | None = None,
    ) -> SqlValidationResult:
        parse_dialect = _to_sqlglot_dialect(dialect)
        violations: list[str] = []
        try:
            parsed_list = sqlglot.parse(sql, read=parse_dialect)
        except Exception as exc:
            return SqlValidationResult(
                is_valid=False, dialect=dialect, violations=[f"SQL_PARSE_ERROR: {exc}"]
            )

        statements = [stmt for stmt in parsed_list if stmt is not None]
        if not statements:
            return SqlValidationResult(is_valid=False, dialect=dialect, violations=["EMPTY_SQL"])

        effective_allowed = (
            allowed_statements
            if allowed_statements is not None
            else (None if allow_ddl else frozenset({AllowedStatement.SELECT}))
        )
        if effective_allowed is not None and len(statements) > 1:
            violations.append(
                f"MULTI_STATEMENT_FORBIDDEN: expected 1 statement, got {len(statements)}"
            )

        referenced_tables: list[str] = []
        referenced_columns: list[str] = []
        for stmt in statements:
            self._check_statement_safety(
                stmt,
                parse_dialect,
                allow_ddl,
                effective_allowed,
                violations,
                referenced_tables,
                referenced_columns,
            )

        self._check_blacklists(blacklists or [], referenced_tables, referenced_columns, violations)

        normalized_sql = sql
        if not violations and len(statements) == 1:
            stmt = statements[0]
            if (
                default_limit is not None
                and isinstance(stmt, exp.Select)
                and stmt.args.get("limit") is None
            ):
                stmt = stmt.limit(default_limit)
            normalized_sql = stmt.sql(dialect=parse_dialect)

        return SqlValidationResult(
            is_valid=len(violations) == 0,
            dialect=dialect,
            normalized_sql=normalized_sql,
            referenced_tables=referenced_tables,
            referenced_columns=referenced_columns,
            violations=violations,
        )
