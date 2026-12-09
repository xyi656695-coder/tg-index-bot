#!/usr/bin/env python3
"""Apply the base schema to the isolated Neon test database only."""
from pathlib import Path
import os
import sys

from dotenv import load_dotenv
import psycopg

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env.test", override=True)

dsn = os.getenv("TEST_DATABASE_URL", "").strip()
if not dsn:
    raise SystemExit("STOP: TEST_DATABASE_URL is missing from .env.test.")
if not dsn.startswith(("postgresql://", "postgres://")):
    raise SystemExit("STOP: TEST_DATABASE_URL is not a PostgreSQL URL.")

sql_path = ROOT / "migrations" / "20261209_000_test_base_schema.sql"
if not sql_path.is_file():
    # Also accept the SQL file beside this script for simple local setups.
    sql_path = ROOT / "20261209_000_test_base_schema.sql"
if not sql_path.is_file():
    raise SystemExit("STOP: cannot find migrations/20261209_000_test_base_schema.sql")

print("Connecting using TEST_DATABASE_URL only...")
with psycopg.connect(dsn, connect_timeout=15, autocommit=True) as conn:
    host = conn.info.host or ""
    dbname = conn.info.dbname or ""
    if "neon.tech" not in host.lower():
        raise SystemExit("STOP: host is not recognized as Neon. No SQL was executed.")
    if dbname != "neondb":
        raise SystemExit(f"STOP: expected test database 'neondb', got {dbname!r}. No SQL was executed.")

    before = conn.execute("""
        SELECT COUNT(*) FROM information_schema.tables
        WHERE table_schema='public' AND table_type='BASE TABLE'
    """).fetchone()[0]
    if before != 0:
        raise SystemExit(
            f"STOP: public schema already has {before} tables. "
            "No SQL was executed; ask for a schema review first."
        )

    sql = sql_path.read_text(encoding="utf-8")
    conn.execute(sql, prepare=False)

    after = conn.execute("""
        SELECT COUNT(*) FROM information_schema.tables
        WHERE table_schema='public' AND table_type='BASE TABLE'
    """).fetchone()[0]
    print("Base schema applied successfully.")
    print(f"Database: {dbname}")
    print(f"Public tables before: {before}")
    print(f"Public tables after: {after}")
    print("Only TEST_DATABASE_URL was used. No production DATABASE_URL was read.")
