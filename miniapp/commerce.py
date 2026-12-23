"""Read-only merchant, advertising plans and authenticated own-order views."""
from __future__ import annotations

from decimal import Decimal
import os
import re
from typing import Any

ORDERS_PER_PAGE = 10
BOT_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")

# Explicit projections: no payment proof, TXID, wallet, other user, contact,
# audit, review or private message identifiers are returned to the client.
PLANS_SQL = """
    SELECT code, name, amount_usdt, duration_days, description
    FROM plans
    WHERE is_active IS TRUE
    ORDER BY sort_order ASC, code ASC
    LIMIT 100
"""
MERCHANT_SQL = """
    SELECT display_name
    FROM merchant_profiles
    WHERE telegram_user_id = %s
    ORDER BY updated_at DESC NULLS LAST, id DESC
    LIMIT 1
"""
ORDERS_SQL = """
    SELECT o.id, o.merchant_name, o.plan_name, o.amount_usdt, o.status,
           o.created_at, o.starts_at, o.expires_at, a.status AS ad_status
    FROM orders o
    LEFT JOIN LATERAL (
        SELECT status FROM advertisements
        WHERE order_id=o.id
        ORDER BY created_at DESC NULLS LAST, id DESC
        LIMIT 1
    ) a ON TRUE
    WHERE o.user_id = %s AND o.is_test_order IS FALSE
    ORDER BY o.created_at DESC NULLS LAST, o.id DESC
    LIMIT %s OFFSET %s
"""


def configured_bot_link() -> str:
    username = os.getenv("MINIAPP_BOT_USERNAME", "").strip().removeprefix("@")
    if BOT_NAME.fullmatch(username) and username.lower().endswith("bot"):
        return "https://t.me/" + username.lower()
    return ""


def amount_text(value: Any) -> str:
    """Preserve PostgreSQL NUMERIC accuracy without binary float conversion."""
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0:
        raise ValueError("invalid amount")
    text = format(amount, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def date_text(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def plan_view(row: dict) -> dict:
    return {"code": str(row["code"]), "name": str(row["name"]),
            "amount_usdt": amount_text(row["amount_usdt"]),
            "duration_days": int(row["duration_days"]),
            "description": str(row.get("description") or "")[:500]}


def order_view(row: dict) -> dict:
    return {"id": str(row["id"]), "merchant_name": str(row["merchant_name"]),
            "plan_name": str(row["plan_name"]),
            "amount_usdt": amount_text(row["amount_usdt"]),
            "status": str(row["status"]),
            "ad_status": str(row["ad_status"]) if row.get("ad_status") else None,
            "created_at": date_text(row.get("created_at")),
            "starts_at": date_text(row.get("starts_at")),
            "expires_at": date_text(row.get("expires_at"))}


def read_commerce(conn, verified_user_id: int) -> dict:
    """User ID derives from verified initData; never a client query parameter."""
    plans = conn.execute(PLANS_SQL).fetchall()
    profile = conn.execute(MERCHANT_SQL, (verified_user_id,)).fetchone()
    return {"plans": [plan_view(row) for row in plans],
            "merchant": {"display_name": str(profile["display_name"] or "")}
            if profile else None,
            "bot_link": configured_bot_link(),
            "demo": False}


def read_orders(conn, verified_user_id: int, page: int) -> dict:
    if not 1 <= page <= 1000:
        raise ValueError("invalid order page")
    rows = conn.execute(ORDERS_SQL, (verified_user_id, ORDERS_PER_PAGE + 1,
                                    (page - 1) * ORDERS_PER_PAGE)).fetchall()
    return {"items": [order_view(row) for row in rows[:ORDERS_PER_PAGE]],
            "page": page, "has_more": len(rows) > ORDERS_PER_PAGE,
            "demo": False}


def database_view(user_id: int, page: int | None = None) -> dict:
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5,
                         sslmode=os.getenv("DB_SSLMODE", "require"),
                         row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '5s'")
        return read_commerce(conn, user_id) if page is None else read_orders(conn, user_id, page)
