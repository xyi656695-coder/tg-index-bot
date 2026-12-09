"""Read-only preflight for the Phase 5-7 PostgreSQL schema.

This script never applies migrations or changes application data.
It checks DATABASE_URL only after an explicit READ_ONLY confirmation.
"""
from __future__ import annotations

import os
import sys

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row


REQUIRED_TABLES = {
    "schema_migrations",
    "resource_review_events",
    "resource_link_checks",
    "recommendation_settings",
    "merchant_profiles",
    "promotion_events",
}

REQUIRED_COLUMNS = {
    "resources": {
        "is_featured",
        "featured_rank",
        "submitted_source",
        "link_last_checked_at",
        "link_health",
    },
}

REQUIRED_INDEXES = {
    "uq_resources_directory_id",
    "idx_resources_featured",
    "idx_resource_review_events_resource",
    "idx_resource_link_checks_resource",
    "idx_promotion_events_order_time",
}


def main() -> int:
    # Read only the normal local .env file; never load .env.test or fall back
    # from DATABASE_URL to TEST_DATABASE_URL.
    load_dotenv(".env", override=False)

    if os.getenv("PHASE57_SCHEMA_PREFLIGHT") != "READ_ONLY":
        print("为防止误操作，请先设置：$env:PHASE57_SCHEMA_PREFLIGHT='READ_ONLY'")
        return 2

    dsn = os.getenv("DATABASE_URL", "").strip()
    if not dsn:
        print("未找到 DATABASE_URL。未连接数据库。")
        return 2
    if dsn.startswith("postgres://"):
        dsn = "postgresql://" + dsn[len("postgres://"):]

    try:
        with psycopg.connect(
            dsn,
            connect_timeout=10,
            row_factory=dict_row,
            sslmode=os.getenv("DB_SSLMODE", "require"),
        ) as conn:
            # Must be the first statement in this transaction. All following
            # operations are catalog SELECTs; writes are rejected by PostgreSQL.
            conn.execute("SET TRANSACTION READ ONLY")

            tables = {
                row["table_name"]
                for row in conn.execute(
                    """SELECT table_name
                       FROM information_schema.tables
                       WHERE table_schema='public'
                         AND table_type='BASE TABLE'
                         AND table_name = ANY(%s)""",
                    (sorted(REQUIRED_TABLES),),
                ).fetchall()
            }

            columns = {
                row["column_name"]
                for row in conn.execute(
                    """SELECT column_name
                       FROM information_schema.columns
                       WHERE table_schema='public'
                         AND table_name='resources'
                         AND column_name = ANY(%s)""",
                    (sorted(REQUIRED_COLUMNS["resources"]),),
                ).fetchall()
            }

            indexes = {
                row["indexname"]
                for row in conn.execute(
                    """SELECT indexname
                       FROM pg_indexes
                       WHERE schemaname='public'
                         AND indexname = ANY(%s)""",
                    (sorted(REQUIRED_INDEXES),),
                ).fetchall()
            }
    except Exception as exc:
        print(f"只读检查失败：{type(exc).__name__}: {exc}")
        return 2

    missing_tables = sorted(REQUIRED_TABLES - tables)
    missing_columns = sorted(REQUIRED_COLUMNS["resources"] - columns)
    missing_indexes = sorted(REQUIRED_INDEXES - indexes)

    print("Phase 5-7 PostgreSQL schema preflight（只读）")
    print(f"必需表：{len(tables)}/{len(REQUIRED_TABLES)}")
    print(f"resources 字段：{len(columns)}/{len(REQUIRED_COLUMNS['resources'])}")
    print(f"迁移索引：{len(indexes)}/{len(REQUIRED_INDEXES)}")

    if missing_tables or missing_columns or missing_indexes:
        print("\n状态：BLOCKED（数据库迁移尚未完整应用）")
        if missing_tables:
            print("缺少表：" + ", ".join(missing_tables))
        if missing_columns:
            print("缺少 resources 字段：" + ", ".join(missing_columns))
        if missing_indexes:
            print("缺少索引：" + ", ".join(missing_indexes))
        print("\n本工具没有修改数据库。请先完成备份与测试库验证，再安排生产迁移。")
        return 1

    print("\n状态：READY（检查到所需表、字段和索引）")
    print("本工具只读取数据库目录，没有执行任何迁移。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
