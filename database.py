"""PostgreSQL persistence for the tg-index-bot commercial system.

Set DATABASE_URL to the Render PostgreSQL External Database URL.
This module is intentionally separate from bot.py so the existing bot remains
available until the database has been provisioned and the commerce handlers
are enabled in a later deployment stage.
"""
from __future__ import annotations

import os
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.rows import dict_row

SCHEMA_SQL = r"""CREATE TABLE IF NOT EXISTS app_users (
    telegram_user_id BIGINT PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS categories (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS resources (
    id BIGSERIAL PRIMARY KEY,
    category_id BIGINT REFERENCES categories(id) ON DELETE RESTRICT,
    name TEXT NOT NULL,
    link TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'approved'
        CHECK (status IN ('pending', 'approved', 'rejected', 'disabled')),
    created_by BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS plans (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    amount_usdt NUMERIC(18, 6) NOT NULL CHECK (amount_usdt >= 0),
    duration_days INTEGER NOT NULL DEFAULT 0 CHECK (duration_days >= 0),
    description TEXT NOT NULL DEFAULT '',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    sort_order INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS orders (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    username TEXT,
    merchant_name TEXT NOT NULL,
    resource_link TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    image_file_id TEXT,
    plan_code TEXT NOT NULL REFERENCES plans(code) ON DELETE RESTRICT,
    plan_name TEXT NOT NULL,
    amount_usdt NUMERIC(18, 6) NOT NULL CHECK (amount_usdt >= 0),
    payment_network TEXT,
    payment_txid TEXT,
    payment_proof_file_id TEXT,
    status TEXT NOT NULL DEFAULT 'awaiting_payment'
        CHECK (status IN ('awaiting_payment', 'pending_review', 'approved', 'rejected', 'expired', 'cancelled')),
    review_note TEXT,
    reviewed_by BIGINT,
    reviewed_at TIMESTAMPTZ,
    channel_message_id BIGINT,
    starts_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS advertisements (
    id BIGSERIAL PRIMARY KEY,
    order_id BIGINT NOT NULL UNIQUE REFERENCES orders(id) ON DELETE RESTRICT,
    channel_message_id BIGINT,
    status TEXT NOT NULL DEFAULT 'scheduled'
        CHECK (status IN ('scheduled', 'published', 'expired', 'removed', 'failed')),
    starts_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id BIGSERIAL PRIMARY KEY,
    actor_user_id BIGINT NOT NULL,
    action TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_orders_status_created ON orders(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_orders_user_created ON orders(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ads_status_expiry ON advertisements(status, expires_at);
CREATE INDEX IF NOT EXISTS idx_resources_category_status ON resources(category_id, status);
"""


def database_url() -> str:
    value = os.getenv("DATABASE_URL", "").strip()
    if not value:
        raise RuntimeError(
            "DATABASE_URL is not configured. Add the PostgreSQL External Database URL "
            "to the Render service Environment before enabling commerce features."
        )
    # Render may provide postgres:// while psycopg accepts postgresql://.
    if value.startswith("postgres://"):
        value = "postgresql://" + value[len("postgres://"):]
    return value


def connect() -> psycopg.Connection:
    return psycopg.connect(
        database_url(),
        connect_timeout=10,
        row_factory=dict_row,
        sslmode=os.getenv("DB_SSLMODE", "require"),
    )


def init_db() -> None:
    """Create the commercial schema; safe to call on every application startup."""
    with connect() as conn:
        conn.execute(SCHEMA_SQL)


def upsert_user(user_id: int, username: str | None, first_name: str | None) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO app_users (telegram_user_id, username, first_name)
            VALUES (%s, %s, %s)
            ON CONFLICT (telegram_user_id) DO UPDATE SET
                username = EXCLUDED.username,
                first_name = EXCLUDED.first_name,
                last_seen_at = NOW()
            """,
            (user_id, username, first_name),
        )


def list_active_plans() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT code, name, amount_usdt, duration_days, description
            FROM plans WHERE is_active = TRUE ORDER BY sort_order, code
            """
        ).fetchall()
    return list(rows)


def create_order(
    *,
    user_id: int,
    username: str | None,
    merchant_name: str,
    resource_link: str,
    description: str,
    image_file_id: str | None,
    plan_code: str,
) -> dict[str, Any]:
    with connect() as conn:
        plan = conn.execute(
            """
            SELECT code, name, amount_usdt, duration_days
            FROM plans WHERE code = %s AND is_active = TRUE
            """,
            (plan_code,),
        ).fetchone()
        if not plan:
            raise ValueError("套餐不存在或已暂停销售。")
        order = conn.execute(
            """
            INSERT INTO orders (
                user_id, username, merchant_name, resource_link, description,
                image_file_id, plan_code, plan_name, amount_usdt
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id, user_id, merchant_name, plan_name, amount_usdt, status, created_at
            """,
            (
                user_id, username, merchant_name, resource_link, description,
                image_file_id, plan["code"], plan["name"], Decimal(plan["amount_usdt"]),
            ),
        ).fetchone()
    return dict(order)


def get_order(order_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = %s", (order_id,)).fetchone()
    return dict(row) if row else None


def list_pending_orders(limit: int = 20) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, user_id, username, merchant_name, resource_link, plan_name,
                   amount_usdt, payment_network, payment_txid, payment_proof_file_id, created_at
            FROM orders WHERE status = 'pending_review'
            ORDER BY created_at ASC LIMIT %s
            """,
            (max(1, min(limit, 100)),),
        ).fetchall()
    return list(rows)


def submit_payment_proof(
    order_id: int,
    user_id: int,
    proof_file_id: str,
    network: str | None = None,
    txid: str | None = None,
) -> bool:
    with connect() as conn:
        result = conn.execute(
            """
            UPDATE orders SET
                payment_proof_file_id = %s,
                payment_network = %s,
                payment_txid = %s,
                status = 'pending_review',
                updated_at = NOW()
            WHERE id = %s AND user_id = %s AND status = 'awaiting_payment'
            """,
            (proof_file_id, network, txid, order_id, user_id),
        )
    return result.rowcount == 1


def review_order(
    order_id: int,
    reviewer_id: int,
    approved: bool,
    note: str = "",
) -> dict[str, Any] | None:
    new_status = "approved" if approved else "rejected"
    with connect() as conn:
        row = conn.execute(
            """
            UPDATE orders SET status = %s, review_note = %s,
                reviewed_by = %s, reviewed_at = NOW(), updated_at = NOW()
            WHERE id = %s AND status = 'pending_review'
            RETURNING *
            """,
            (new_status, note, reviewer_id, order_id),
        ).fetchone()
    return dict(row) if row else None


def record_published_ad(order_id: int, message_id: int, duration_days: int) -> None:
    with connect() as conn:
        row = conn.execute(
            "SELECT starts_at, expires_at FROM orders WHERE id = %s AND status = 'approved' FOR UPDATE",
            (order_id,),
        ).fetchone()
        if not row:
            raise ValueError("订单不存在或尚未审核通过。")
        conn.execute(
            """
            UPDATE orders SET channel_message_id = %s,
                starts_at = NOW(),
                expires_at = CASE WHEN %s > 0 THEN NOW() + (%s * INTERVAL '1 day') ELSE NULL END,
                updated_at = NOW()
            WHERE id = %s
            """,
            (message_id, duration_days, duration_days, order_id),
        )
        conn.execute(
            """
            INSERT INTO advertisements (order_id, channel_message_id, status, starts_at, expires_at)
            SELECT id, %s, 'published', starts_at, expires_at
            FROM orders WHERE id = %s
            ON CONFLICT (order_id) DO UPDATE SET
                channel_message_id = EXCLUDED.channel_message_id,
                status = 'published',
                starts_at = EXCLUDED.starts_at,
                expires_at = EXCLUDED.expires_at
            """,
            (message_id, order_id),
        )


def write_audit_log(
    actor_user_id: int,
    action: str,
    target_type: str,
    target_id: str,
    details: dict[str, Any] | None = None,
) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO audit_logs (actor_user_id, action, target_type, target_id, details)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (actor_user_id, action, target_type, target_id, psycopg.types.json.Jsonb(details or {})),
        )
