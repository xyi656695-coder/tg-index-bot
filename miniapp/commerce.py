"""Read-only merchant, advertising, owner order and administrative views."""
from __future__ import annotations

from decimal import Decimal
import os
import re
from typing import Any

ORDERS_PER_PAGE = 10
ORDER_STATUSES = ("awaiting_payment", "pending_review", "approved", "rejected", "expired", "cancelled")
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
ORDER_COLUMNS = """
    SELECT o.id, o.merchant_name, o.plan_name, o.amount_usdt, o.status,
           o.created_at, o.starts_at, o.expires_at, a.status AS ad_status
    FROM orders o
    LEFT JOIN LATERAL (
        SELECT status FROM advertisements
        WHERE order_id=o.id
        ORDER BY created_at DESC NULLS LAST, id DESC
        LIMIT 1
    ) a ON TRUE
"""
ORDER_SORT = " ORDER BY o.created_at DESC NULLS LAST, o.id DESC LIMIT %s OFFSET %s"
OWNER_SCOPE = " WHERE o.user_id = %s AND o.is_test_order IS FALSE"
ADMIN_SCOPE = " WHERE o.is_test_order IS FALSE"
ORDERS_SQL = ORDER_COLUMNS + OWNER_SCOPE + ORDER_SORT
FILTERED_ORDERS_SQL = ORDER_COLUMNS + OWNER_SCOPE + " AND o.status = %s" + ORDER_SORT
ADMIN_ORDERS_SQL = ORDER_COLUMNS + ADMIN_SCOPE + ORDER_SORT
ADMIN_FILTERED_ORDERS_SQL = ORDER_COLUMNS + ADMIN_SCOPE + " AND o.status = %s" + ORDER_SORT
ADMIN_COUNTS_SQL = "SELECT status, COUNT(*) AS count FROM orders WHERE is_test_order IS FALSE GROUP BY status"
ORDER_DETAIL_SQL = """
    SELECT o.id, o.merchant_name, o.plan_name, o.amount_usdt, o.status,
           o.created_at, o.starts_at, o.expires_at, a.status AS ad_status,
           o.resource_link, o.description,
           NULLIF(BTRIM(o.payment_proof_file_id), '') IS NOT NULL AS proof_present,
           NULLIF(BTRIM(o.payment_txid), '') IS NOT NULL AS reference_present
    FROM orders o
    LEFT JOIN LATERAL (
        SELECT status FROM advertisements WHERE order_id=o.id
        ORDER BY created_at DESC NULLS LAST, id DESC LIMIT 1
    ) a ON TRUE
    WHERE o.user_id = %s AND o.id = %s AND o.is_test_order IS FALSE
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


def validate_order_filter(page: int, status: str) -> None:
    if not 1 <= page <= 1000 or status not in ("all", *ORDER_STATUSES):
        raise ValueError("invalid order filter")


def orders_page(rows, page: int, status: str) -> dict:
    return {"items": [order_view(row) for row in rows[:ORDERS_PER_PAGE]],
            "page": page, "status": status, "has_more": len(rows) > ORDERS_PER_PAGE,
            "demo": False}


def read_orders(conn, verified_user_id: int, page: int, status: str = "all") -> dict:
    validate_order_filter(page, status)
    args = (verified_user_id,) if status == "all" else (verified_user_id, status)
    sql = ORDERS_SQL if status == "all" else FILTERED_ORDERS_SQL
    rows = conn.execute(sql, (*args, ORDERS_PER_PAGE + 1,
                              (page - 1) * ORDERS_PER_PAGE)).fetchall()
    return orders_page(rows, page, status)


def read_order_detail(conn, verified_user_id: int, order_id: int) -> dict | None:
    if not 1 <= order_id <= 9223372036854775807:
        raise ValueError("invalid order identifier")
    row = conn.execute(ORDER_DETAIL_SQL, (verified_user_id, order_id)).fetchone()
    if not row:
        return None
    item = order_view(row)
    item.update({"resource_link": str(row.get("resource_link") or "")[:1000],
                 "description": str(row.get("description") or "")[:500],
                 "proof_present": row.get("proof_present") is True,
                 "reference_present": row.get("reference_present") is True})
    return item


def read_admin_orders(conn, page: int, status: str = "all") -> dict:
    # Only callable across the HTTP boundary after signed administrator verification.
    validate_order_filter(page, status)
    counts = {key: 0 for key in ORDER_STATUSES}
    counts["other"] = 0
    for row in conn.execute(ADMIN_COUNTS_SQL).fetchall():
        key = row["status"] if row["status"] in ORDER_STATUSES else "other"
        counts[key] += int(row["count"])
    sql = ADMIN_ORDERS_SQL if status == "all" else ADMIN_FILTERED_ORDERS_SQL
    args = () if status == "all" else (status,)
    rows = conn.execute(sql, (*args, ORDERS_PER_PAGE + 1,
                              (page - 1) * ORDERS_PER_PAGE)).fetchall()
    return {**orders_page(rows, page, status), "counts": counts, "total": sum(counts.values())}


def connection():
    import psycopg
    from psycopg.rows import dict_row
    return psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5,
                           sslmode=os.getenv("DB_SSLMODE", "require"), row_factory=dict_row)


def readonly(conn):
    conn.execute("SET TRANSACTION READ ONLY")
    conn.execute("SET LOCAL statement_timeout = '5s'")


def database_view(user_id: int, page: int | None = None, status: str = "all") -> dict:
    with connection() as conn:
        readonly(conn)
        return read_commerce(conn, user_id) if page is None else read_orders(conn, user_id, page, status)


def database_order_detail(user_id: int, order_id: int) -> dict | None:
    with connection() as conn:
        readonly(conn)
        return read_order_detail(conn, user_id, order_id)


def database_admin_orders(page: int, status: str = "all") -> dict:
    with connection() as conn:
        # One consistent read-only snapshot for counts and page, even during Bot updates.
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '5s'")
        return read_admin_orders(conn, page, status)
