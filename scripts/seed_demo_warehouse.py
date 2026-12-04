"""Generate a zero-friction local e-commerce demo SQLite warehouse for 3-minute Quickstart."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path


def seed_demo_warehouse(db_path: str | Path = "demo_warehouse.db") -> Path:
    target = Path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()

    with sqlite3.connect(target) as conn:
        conn.executescript(
            """
            CREATE TABLE ads_traffic_dau_d (
                dt TEXT NOT NULL,
                channel TEXT NOT NULL,
                dau INTEGER NOT NULL
            );

            CREATE TABLE ads_product_sales_d (
                dt TEXT NOT NULL,
                category TEXT NOT NULL,
                brand TEXT NOT NULL,
                sales_qty INTEGER NOT NULL,
                sales_amt REAL NOT NULL
            );

            CREATE TABLE dwd_trade_orders_d (
                order_id TEXT PRIMARY KEY,
                dt TEXT NOT NULL,
                user_id TEXT NOT NULL,
                region TEXT NOT NULL,
                pay_amount REAL NOT NULL,
                is_test INTEGER NOT NULL,
                status TEXT NOT NULL
            );
            """
        )

        base_day = date(2026, 11, 27)
        dau_rows = []
        for offset in range(7):
            d = (base_day + timedelta(days=offset)).isoformat()
            dau_rows.append((d, "app", 12000 + offset * 350))
            dau_rows.append((d, "mini_program", 4200 + offset * 120))
        conn.executemany("INSERT INTO ads_traffic_dau_d VALUES (?, ?, ?)", dau_rows)

        sales_rows = [
            ("2026-12-03", "Electronics", "Acme", 150, 120000.0),
            ("2026-12-03", "Electronics", "Nova", 95, 84500.0),
            ("2026-12-03", "Apparel", "Loom", 410, 61500.0),
            ("2026-12-03", "Home", "Zen", 230, 48300.0),
        ]
        conn.executemany("INSERT INTO ads_product_sales_d VALUES (?, ?, ?, ?, ?)", sales_rows)

        order_rows = [
            ("ORD-1001", "2026-12-03", "U001", "华东", 6200.0, 0, "paid"),
            ("ORD-1002", "2026-12-03", "U002", "华东", 8100.0, 1, "paid"),
            ("ORD-1003", "2026-12-03", "U003", "华东", 5400.0, 0, "cancelled"),
            ("ORD-1004", "2026-12-03", "U004", "华北", 7300.0, 0, "paid"),
            ("ORD-1005", "2026-12-03", "U005", "华东", 3200.0, 0, "paid"),
        ]
        conn.executemany("INSERT INTO dwd_trade_orders_d VALUES (?, ?, ?, ?, ?, ?, ?)", order_rows)
        conn.commit()
    return target


if __name__ == "__main__":
    out = seed_demo_warehouse()
    print(f"Seeded demo warehouse at: {out.resolve()}")
