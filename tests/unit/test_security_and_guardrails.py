"""L1 unit tests: SecretCipher, No-Delete SQL AST, Blacklist, and multi-dialect transpile."""

from __future__ import annotations

import pytest
from oda_core.models import BlacklistRule, ColumnMeta
from oda_core.security import SecretCipher, SqlglotValidator, map_mysql_to_clickhouse_ddl


def test_secret_cipher_roundtrip_and_mask() -> None:
    master_key = SecretCipher.generate_master_key()
    cipher = SecretCipher(master_key=master_key)
    raw = "AIzaSyExampleGeminiKey12345"
    encrypted = cipher.encrypt(raw)
    assert raw not in encrypted
    assert cipher.decrypt(encrypted) == raw
    assert SecretCipher.mask_secret(raw) == "AIz****2345"


def test_secret_cipher_rejects_placeholder_key() -> None:
    with pytest.raises(ValueError, match="ODA_MASTER_KEY"):
        SecretCipher(master_key="replace-with-generated-fernet-master-key")


def test_sqlglot_blocks_destructive_statements() -> None:
    validator = SqlglotValidator()
    for bad_sql in [
        "DROP TABLE tmp_old_users",
        "DELETE FROM trade.dwd_trade_orders_d WHERE dt = '2026-12-01'",
        "TRUNCATE TABLE traffic.ads_traffic_dau_d",
        "ALTER TABLE trade.dwd_trade_orders_d DROP COLUMN region",
    ]:
        res = validator.validate_safe(bad_sql, dialect="mysql")
        assert not res.is_valid
        assert any("NO_DELETE_VIOLATION" in v for v in res.violations)


def test_sqlglot_blocks_blacklisted_table_and_sensitive_column() -> None:
    validator = SqlglotValidator()
    rules = [
        BlacklistRule(rule_id="r1", target_type="table", target_pattern="ods_raw.*"),
        BlacklistRule(
            rule_id="r2",
            target_type="column",
            target_pattern="*.phone",
            action="DENY_EXPORT",
        ),
    ]
    res = validator.validate_safe(
        "SELECT order_id, phone FROM ods_raw.user_orders",
        dialect="mysql",
        blacklists=rules,
    )
    assert not res.is_valid
    assert any("BLACKLIST_TABLE_VIOLATION" in v for v in res.violations)
    assert any("SENSITIVE_COLUMN_VIOLATION" in v for v in res.violations)


def test_sqlglot_injects_limit_and_transpiles_dialects() -> None:
    validator = SqlglotValidator()
    res = validator.validate_safe(
        "SELECT dt, SUM(dau) FROM ads_traffic_dau_d GROUP BY dt",
        dialect="sqlite",
        default_limit=50,
    )
    assert res.is_valid
    assert "LIMIT 50" in res.normalized_sql.upper()

    ck_sql = validator.transpile(
        "SELECT DATE_SUB(CURRENT_DATE, INTERVAL 7 DAY)",
        read_dialect="mysql",
        write_dialect="clickhouse",
    )
    assert ck_sql


def test_mysql_to_clickhouse_ddl_maps_types_and_strips_sensitive_columns() -> None:
    cols = [
        ColumnMeta(name="id", data_type="BIGINT"),
        ColumnMeta(name="phone", data_type="VARCHAR(32)"),
        ColumnMeta(name="pay_amount", data_type="DECIMAL(18,2)"),
        ColumnMeta(name="updated_at", data_type="DATETIME"),
    ]
    rules = [BlacklistRule(rule_id="r_p", target_type="column", target_pattern="*.phone")]
    ddl, safe_cols, stripped = map_mysql_to_clickhouse_ddl("ods.t", cols, rules)
    assert stripped == ["phone"]
    assert [c.data_type for c in safe_cols] == ["Int64", "Decimal(18, 2)", "DateTime"]
    assert "MergeTree" in ddl
    val = SqlglotValidator().validate_safe(
        ddl, dialect="clickhouse", allow_ddl=True, default_limit=None
    )
    assert val.is_valid
