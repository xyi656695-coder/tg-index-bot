"""PostgreSQL persistence for tg-index-bot orders and manual USDT review."""
from __future__ import annotations

import os
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

SCHEMA_SQL = r"""
CREATE TABLE IF NOT EXISTS app_users (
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
ALTER TABLE resources ADD COLUMN IF NOT EXISTS review_note TEXT;
ALTER TABLE resources ADD COLUMN IF NOT EXISTS reviewed_by BIGINT;
ALTER TABLE resources ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ;
ALTER TABLE resources ADD COLUMN IF NOT EXISTS directory_id BIGINT;
CREATE TABLE IF NOT EXISTS resource_click_stats (
    directory_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '未分类',
    clicks BIGINT NOT NULL DEFAULT 0 CHECK (clicks >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_resource_click_stats_clicks
    ON resource_click_stats (clicks DESC, updated_at DESC);
CREATE TABLE IF NOT EXISTS resource_click_daily (
    directory_id TEXT NOT NULL,
    click_date DATE NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '未分类',
    clicks BIGINT NOT NULL DEFAULT 0 CHECK (clicks >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (directory_id, click_date)
);
CREATE INDEX IF NOT EXISTS idx_resource_click_daily_date_clicks
    ON resource_click_daily (click_date, clicks DESC, updated_at DESC);
CREATE TABLE IF NOT EXISTS resource_click_dedupe (
    telegram_user_id BIGINT NOT NULL,
    directory_id TEXT NOT NULL,
    last_clicked_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (telegram_user_id, directory_id)
);
CREATE INDEX IF NOT EXISTS idx_resource_click_dedupe_last_clicked
    ON resource_click_dedupe (last_clicked_at);
CREATE TABLE IF NOT EXISTS resource_click_events (
    id BIGSERIAL PRIMARY KEY,
    telegram_user_id BIGINT NOT NULL,
    directory_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_resource_click_events_created
    ON resource_click_events (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_resource_click_events_user_created
    ON resource_click_events (telegram_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_resource_click_events_resource_created
    ON resource_click_events (directory_id, created_at DESC);
CREATE TABLE IF NOT EXISTS resource_click_anomaly_state (
    anomaly_type TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    last_alert_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (anomaly_type, entity_key)
);
CREATE TABLE IF NOT EXISTS resource_click_anomalies (
    id BIGSERIAL PRIMARY KEY,
    anomaly_type TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    observed_count INTEGER NOT NULL,
    threshold_count INTEGER NOT NULL,
    window_minutes INTEGER NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_resource_click_anomalies_created
    ON resource_click_anomalies (created_at DESC);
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
ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS renewal_of_order_id BIGINT REFERENCES orders(id) ON DELETE SET NULL;
ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS expiry_reminder_sent_at TIMESTAMPTZ;
ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS expiry_notice_sent_at TIMESTAMPTZ;
ALTER TABLE orders ADD COLUMN IF NOT EXISTS is_test_order BOOLEAN NOT NULL DEFAULT FALSE;
CREATE INDEX IF NOT EXISTS idx_orders_renewal ON orders(renewal_of_order_id);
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
CREATE TABLE IF NOT EXISTS reminder_test_cases (
    id BIGSERIAL PRIMARY KEY,
    admin_user_id BIGINT NOT NULL,
    merchant_name TEXT NOT NULL DEFAULT '到期提醒测试专用',
    expires_at TIMESTAMPTZ NOT NULL,
    reminder_sent_at TIMESTAMPTZ,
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
CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_payment_txid_unique
    ON orders (LOWER(BTRIM(payment_txid)))
    WHERE payment_txid IS NOT NULL AND BTRIM(payment_txid) <> '';
CREATE INDEX IF NOT EXISTS idx_orders_user_created ON orders(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ads_status_expiry ON advertisements(status, expires_at);
CREATE INDEX IF NOT EXISTS idx_resources_category_status ON resources(category_id, status);

CREATE TABLE IF NOT EXISTS group_member_warnings (
    id BIGSERIAL PRIMARY KEY,
    chat_id BIGINT NOT NULL,
    member_user_id BIGINT NOT NULL,
    actor_user_id BIGINT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_group_member_warnings_member_created
    ON group_member_warnings (chat_id, member_user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS group_warning_settings (
    chat_id BIGINT PRIMARY KEY,
    warning_threshold INTEGER NOT NULL DEFAULT 3 CHECK (warning_threshold BETWEEN 2 AND 10),
    auto_mute BOOLEAN NOT NULL DEFAULT TRUE,
    mute_minutes INTEGER NOT NULL DEFAULT 10 CHECK (mute_minutes BETWEEN 1 AND 1440),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS group_member_activity_daily (
    chat_id BIGINT NOT NULL,
    member_user_id BIGINT NOT NULL,
    activity_date DATE NOT NULL,
    message_count BIGINT NOT NULL DEFAULT 0 CHECK (message_count >= 0),
    username TEXT,
    first_name TEXT,
    last_message_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (chat_id, member_user_id, activity_date)
);
CREATE INDEX IF NOT EXISTS idx_group_member_activity_date
    ON group_member_activity_daily (chat_id, activity_date DESC, message_count DESC);
CREATE TABLE IF NOT EXISTS group_member_join_events (
    id BIGSERIAL PRIMARY KEY,
    chat_id BIGINT NOT NULL,
    member_user_id BIGINT NOT NULL,
    username TEXT,
    first_name TEXT,
    joined_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_group_member_join_events_chat_joined
    ON group_member_join_events (chat_id, joined_at DESC);

CREATE TABLE IF NOT EXISTS group_member_verifications (
    chat_id BIGINT NOT NULL,
    member_user_id BIGINT NOT NULL,
    username TEXT,
    first_name TEXT,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'verified', 'expired', 'cancelled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    verified_at TIMESTAMPTZ,
    PRIMARY KEY (chat_id, member_user_id)
);
CREATE INDEX IF NOT EXISTS idx_group_member_verifications_pending
    ON group_member_verifications (expires_at)
    WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS group_message_reports (
    id BIGSERIAL PRIMARY KEY,
    chat_id BIGINT NOT NULL,
    reporter_user_id BIGINT NOT NULL,
    reported_user_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    message_text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'confirmed_violation', 'false_positive')),
    reviewed_by BIGINT,
    review_note TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reviewed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_group_message_reports_chat_status_created
    ON group_message_reports (chat_id, status, created_at DESC);

CREATE TABLE IF NOT EXISTS resource_feedback (
    id BIGSERIAL PRIMARY KEY,
    directory_id TEXT NOT NULL,
    telegram_user_id BIGINT NOT NULL,
    rating SMALLINT NOT NULL CHECK (rating BETWEEN 1 AND 5),
    comment TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (directory_id, telegram_user_id)
);
CREATE INDEX IF NOT EXISTS idx_resource_feedback_directory
    ON resource_feedback (directory_id, updated_at DESC);
CREATE TABLE IF NOT EXISTS resource_reports (
    id BIGSERIAL PRIMARY KEY,
    directory_id TEXT NOT NULL,
    reporter_user_id BIGINT NOT NULL,
    reason_code TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'in_review', 'resolved', 'dismissed')),
    reviewed_by BIGINT,
    review_note TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_resource_reports_status_created
    ON resource_reports (status, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_resource_reports_resource
    ON resource_reports (directory_id, created_at DESC);
"""

# Initial prices are rounded USDT equivalents of the earlier RMB price list.
# Reference rate checked 2026-12-09: approximately 1 CNY = 0.150 USDT.
DEFAULT_PLANS = [
    ("category_7d", "分类推荐 7天", Decimal("3.00"), 7, "在对应分类中推荐展示", 10),
    ("pin_7d", "分类置顶 7天", Decimal("6.00"), 7, "在对应分类顶部展示", 20),
    ("home_30d", "首页推荐 30天", Decimal("24.00"), 30, "首页精选推荐展示", 30),
    ("channel_ad", "频道图文广告 1次", Decimal("15.00"), 1, "在搜搜公开频道发布一次推广", 40),
    ("merchant_30d", "商家月卡 30天", Decimal("75.00"), 30, "基础推广组合", 50),
    ("pro_30d", "高级月卡 30天", Decimal("150.00"), 30, "多位置推广组合", 60),
    ("brand_30d", "品牌合作 30天", Decimal("300.00"), 30, "品牌定制推广组合", 70),
]


def database_url() -> str:
    value = os.getenv("DATABASE_URL", "").strip()
    if not value:
        raise RuntimeError("Render 环境变量 DATABASE_URL 尚未配置。")
    if value.startswith("postgres://"):
        value = "postgresql://" + value[len("postgres://"):]
    return value


def connect() -> psycopg.Connection:
    return psycopg.connect(
        database_url(), connect_timeout=10, row_factory=dict_row,
        sslmode=os.getenv("DB_SSLMODE", "require"),
    )


def init_db() -> None:
    # Commit schema creation independently so a later seed-data error cannot
    # roll back the tables and leave the bot reporting "plans does not exist".
    statements = [part.strip() for part in SCHEMA_SQL.split(";") if part.strip()]
    with connect() as conn:
        for index, statement in enumerate(statements, start=1):
            try:
                conn.execute(statement)
            except Exception as exc:
                preview = " ".join(statement.split())[:180]
                raise RuntimeError(
                    f"PostgreSQL schema statement {index}/{len(statements)} failed: "
                    f"{type(exc).__name__}: {exc}; SQL={preview}"
                ) from exc

    # Seed plans in a separate transaction; schema remains committed if this fails.
    with connect() as conn:
        try:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO plans (code, name, amount_usdt, duration_days, description, sort_order)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (code) DO NOTHING
                    """,
                    DEFAULT_PLANS,
                )
        except Exception as exc:
            raise RuntimeError(
                f"PostgreSQL default plan seeding failed: {type(exc).__name__}: {exc}"
            ) from exc



def record_group_warning(chat_id: int, member_user_id: int, actor_user_id: int,
                         reason: str) -> dict[str, Any]:
    """Persist one group warning and return the member's lifetime warning count."""
    clean_reason = str(reason or "").strip()[:300] or "未填写原因"
    with connect() as conn:
        row = conn.execute(
            """INSERT INTO group_member_warnings
               (chat_id, member_user_id, actor_user_id, reason)
               VALUES (%s, %s, %s, %s)
               RETURNING id, chat_id, member_user_id, actor_user_id, reason, created_at""",
            (chat_id, member_user_id, actor_user_id, clean_reason),
        ).fetchone()
        count_row = conn.execute(
            """SELECT COUNT(*) AS warning_count
               FROM group_member_warnings
               WHERE chat_id=%s AND member_user_id=%s""",
            (chat_id, member_user_id),
        ).fetchone()
    result = dict(row)
    result["warning_count"] = int(count_row["warning_count"])
    return result





def get_group_antispam_settings(chat_id: int) -> dict[str, Any]:
    """Load durable anti-spam policy from the existing audit log table."""
    with connect() as conn:
        row = conn.execute(
            """SELECT details FROM audit_logs
               WHERE action='group_antispam_settings' AND target_type='group_settings'
                 AND target_id=%s
               ORDER BY created_at DESC, id DESC LIMIT 1""",
            (str(int(chat_id)),),
        ).fetchone()
    settings = {"enabled": False, "threshold": 4}
    if row and isinstance(row.get("details"), dict):
        details = row["details"]
        if isinstance(details.get("enabled"), bool):
            settings["enabled"] = details["enabled"]
        try:
            threshold = int(details.get("threshold", 4))
        except (TypeError, ValueError):
            threshold = 4
        if 3 <= threshold <= 10:
            settings["threshold"] = threshold
    return settings


def set_group_antispam_settings(chat_id: int, actor_user_id: int,
                                settings: dict[str, Any]) -> dict[str, Any]:
    """Persist validated anti-spam policy without changing production schema."""
    enabled = settings.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError("自动防护开关必须是布尔值。")
    threshold = int(settings.get("threshold", 4))
    if not 3 <= threshold <= 10:
        raise ValueError("防刷屏阈值必须在 3 至 10 之间。")
    clean = {"enabled": enabled, "threshold": threshold}
    with connect() as conn:
        conn.execute(
            """INSERT INTO audit_logs
               (actor_user_id, action, target_type, target_id, details)
               VALUES (%s, 'group_antispam_settings', 'group_settings', %s, %s)""",
            (int(actor_user_id), str(int(chat_id)), Jsonb(clean)),
        )
    return clean


def get_group_welcome_settings(chat_id: int) -> dict[str, Any]:
    """Read the latest welcome policy from the existing audit log table."""
    with connect() as conn:
        row = conn.execute(
            """SELECT details FROM audit_logs
               WHERE action='group_welcome_settings' AND target_type='group_settings'
                 AND target_id=%s
               ORDER BY created_at DESC, id DESC LIMIT 1""",
            (str(int(chat_id)),),
        ).fetchone()
    defaults = {"enabled": True, "rules_enabled": True, "welcome_text": ""}
    if row and isinstance(row.get("details"), dict):
        defaults.update({key: row["details"][key] for key in defaults if key in row["details"]})
    return defaults


def set_group_welcome_settings(chat_id: int, actor_user_id: int,
                               settings: dict[str, Any]) -> dict[str, Any]:
    """Persist a complete welcome policy snapshot in audit_logs; no schema change."""
    allowed = {"enabled", "rules_enabled", "welcome_text"}
    if set(settings) != allowed:
        raise ValueError("欢迎设置字段不完整。")
    if not isinstance(settings["enabled"], bool) or not isinstance(settings["rules_enabled"], bool):
        raise ValueError("欢迎和群规开关必须是布尔值。")
    welcome_text = str(settings["welcome_text"] or "").strip()
    if len(welcome_text) > 2500:
        raise ValueError("欢迎语不能超过2500个字符。")
    clean = {
        "enabled": settings["enabled"],
        "rules_enabled": settings["rules_enabled"],
        "welcome_text": welcome_text,
    }
    with connect() as conn:
        conn.execute(
            """INSERT INTO audit_logs
               (actor_user_id, action, target_type, target_id, details)
               VALUES (%s, 'group_welcome_settings', 'group_settings', %s, %s)""",
            (int(actor_user_id), str(int(chat_id)), Jsonb(clean)),
        )
    return clean



def record_group_announcement(*, chat_id: int, actor_user_id: int, message_id: int) -> None:
    """Persist ownership of a bot-created group announcement."""
    with connect() as conn:
        conn.execute(
            """INSERT INTO audit_logs
               (actor_user_id, action, target_type, target_id, details)
               VALUES (%s, 'group_announcement', 'group_announcement', %s, %s)""",
            (int(actor_user_id), str(int(message_id)), Jsonb({"chat_id": int(chat_id)})),
        )


def is_group_announcement(*, chat_id: int, message_id: int) -> bool:
    """Return true only for a message previously registered by /announce."""
    with connect() as conn:
        row = conn.execute(
            """SELECT 1 FROM audit_logs
               WHERE action='group_announcement'
                 AND target_type='group_announcement'
                 AND target_id=%s
                 AND details->>'chat_id'=%s
               LIMIT 1""",
            (str(int(message_id)), str(int(chat_id))),
        ).fetchone()
    return row is not None

def record_group_moderation_action(*, chat_id: int, actor_user_id: int,
                                   action: str, target_user_id: int | None = None,
                                   details: dict[str, Any] | None = None) -> None:
    """Append a successful group moderation action to the existing audit log."""
    allowed = {"warn", "mute", "unmute", "ban", "unban"}
    if action not in allowed:
        raise ValueError("Unsupported group moderation action.")
    target_id = str(target_user_id if target_user_id is not None else chat_id)
    payload = {"chat_id": int(chat_id), **(details or {})}
    with connect() as conn:
        conn.execute(
            """INSERT INTO audit_logs
               (actor_user_id, action, target_type, target_id, details)
               VALUES (%s, %s, 'group_member', %s, %s)""",
            (int(actor_user_id), "group_" + action, target_id, Jsonb(payload)),
        )


def create_group_message_report(*, chat_id: int, reporter_user_id: int,
                               reported_user_id: int, message_id: int,
                               reason: str, message_text: str) -> int:
    """Persist a user report for review by the platform superadmin."""
    with connect() as conn:
        row = conn.execute(
            """INSERT INTO group_message_reports
               (chat_id, reporter_user_id, reported_user_id, message_id, reason, message_text)
               VALUES (%s, %s, %s, %s, %s, %s)
               RETURNING id""",
            (int(chat_id), int(reporter_user_id), int(reported_user_id),
             int(message_id), str(reason)[:200], str(message_text)[:500]),
        ).fetchone()
    return int(row["id"])


def list_group_message_reports(chat_id: int, status: str = "pending",
                               limit: int = 10) -> list[dict[str, Any]]:
    """List group reports, defaulting to pending items only."""
    if status not in {"pending", "confirmed_violation", "false_positive", "all"}:
        raise ValueError("Unsupported group report status.")
    safe_limit = max(1, min(int(limit), 20))
    where_status = "" if status == "all" else " AND status=%s"
    params: tuple[Any, ...] = (int(chat_id),) if status == "all" else (int(chat_id), status)
    with connect() as conn:
        rows = conn.execute(
            """SELECT id, reporter_user_id, reported_user_id, message_id, reason,
                      status, created_at, reviewed_by, review_note
               FROM group_message_reports
               WHERE chat_id=%s""" + where_status +
            " ORDER BY created_at DESC, id DESC LIMIT %s",
            params + (safe_limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_group_message_report(chat_id: int, report_id: int) -> dict[str, Any] | None:
    """Fetch one report only within the specified group."""
    with connect() as conn:
        row = conn.execute(
            """SELECT id, chat_id, reporter_user_id, reported_user_id, message_id,
                      reason, message_text, status, reviewed_by, review_note,
                      created_at, reviewed_at
               FROM group_message_reports
               WHERE chat_id=%s AND id=%s
               LIMIT 1""",
            (int(chat_id), int(report_id)),
        ).fetchone()
    return dict(row) if row else None


def resolve_group_message_report(*, chat_id: int, report_id: int,
                                 status: str, reviewed_by: int,
                                 review_note: str = "") -> bool:
    """Resolve a pending report without taking automatic action against the member."""
    if status not in {"confirmed_violation", "false_positive"}:
        raise ValueError("Status must be confirmed_violation or false_positive.")
    with connect() as conn:
        row = conn.execute(
            """UPDATE group_message_reports
               SET status=%s, reviewed_by=%s, review_note=%s, reviewed_at=NOW()
               WHERE chat_id=%s AND id=%s AND status='pending'
               RETURNING id""",
            (status, int(reviewed_by), str(review_note)[:300],
             int(chat_id), int(report_id)),
        ).fetchone()
    return row is not None


def list_recent_group_moderation_actions(chat_id: int, limit: int = 20) -> list[dict[str, Any]]:
    """Return recent group moderation audit entries without exposing unrelated audits."""
    safe_limit = max(1, min(int(limit), 50))
    with connect() as conn:
        rows = conn.execute(
            """SELECT actor_user_id, action, target_id, details, created_at
               FROM audit_logs
               WHERE action IN ('group_warn','group_mute','group_unmute',
                                'group_ban','group_unban')
                 AND details->>'chat_id' = %s
               ORDER BY created_at DESC, id DESC
               LIMIT %s""",
            (str(int(chat_id)), safe_limit),
        ).fetchall()
    return [dict(row) for row in rows]

def list_group_warnings(chat_id: int, member_user_id: int,
                        limit: int = 10) -> list[dict[str, Any]]:
    """Return the most recent persistent warnings for one member in one group."""
    safe_limit = max(1, min(int(limit), 20))
    with connect() as conn:
        rows = conn.execute(
            """SELECT id, actor_user_id, reason, created_at
               FROM group_member_warnings
               WHERE chat_id=%s AND member_user_id=%s
               ORDER BY created_at DESC, id DESC
               LIMIT %s""",
            (chat_id, member_user_id, safe_limit),
        ).fetchall()
    return [dict(row) for row in rows]


def get_group_warning_settings(chat_id: int) -> dict[str, Any]:
    """Return the group's warning policy or safe defaults."""
    with connect() as conn:
        row = conn.execute(
            """SELECT warning_threshold, auto_mute, mute_minutes
               FROM group_warning_settings WHERE chat_id=%s""",
            (chat_id,),
        ).fetchone()
    # New groups default to a cautious three-warning / ten-minute mute policy.
    # An explicitly saved group policy (including auto_mute=False) always wins.
    return dict(row) if row else {
        "warning_threshold": 3, "auto_mute": True, "mute_minutes": 10
    }


def set_group_warning_settings(chat_id: int, warning_threshold: int,
                               auto_mute: bool, mute_minutes: int) -> dict[str, Any]:
    """Persist the group's warning policy."""
    if not 2 <= int(warning_threshold) <= 10:
        raise ValueError("警告阈值必须在 2 至 10 次之间。")
    if not 1 <= int(mute_minutes) <= 1440:
        raise ValueError("自动禁言时长必须在 1 至 1440 分钟之间。")
    with connect() as conn:
        row = conn.execute(
            """INSERT INTO group_warning_settings
               (chat_id, warning_threshold, auto_mute, mute_minutes, updated_at)
               VALUES (%s, %s, %s, %s, NOW())
               ON CONFLICT (chat_id) DO UPDATE SET
                 warning_threshold=EXCLUDED.warning_threshold,
                 auto_mute=EXCLUDED.auto_mute,
                 mute_minutes=EXCLUDED.mute_minutes,
                 updated_at=NOW()
               RETURNING warning_threshold, auto_mute, mute_minutes""",
            (chat_id, int(warning_threshold), bool(auto_mute), int(mute_minutes)),
        ).fetchone()
    return dict(row)


def record_group_message_activity(chat_id: int, member_user_id: int,
                                  username: str | None = None,
                                  first_name: str | None = None) -> None:
    """Increment one member's daily group activity counter (Manila calendar day)."""
    with connect() as conn:
        conn.execute(
            """INSERT INTO group_member_activity_daily
               (chat_id,member_user_id,activity_date,message_count,username,first_name,last_message_at)
               VALUES (%s,%s,(NOW() AT TIME ZONE 'Asia/Manila')::date,1,%s,%s,NOW())
               ON CONFLICT (chat_id,member_user_id,activity_date) DO UPDATE SET
                 message_count=group_member_activity_daily.message_count+1,
                 username=COALESCE(EXCLUDED.username,group_member_activity_daily.username),
                 first_name=COALESCE(EXCLUDED.first_name,group_member_activity_daily.first_name),
                 last_message_at=NOW()""",
            (int(chat_id), int(member_user_id), username, first_name),
        )


def record_group_member_join(chat_id: int, member_user_id: int,
                             username: str | None = None,
                             first_name: str | None = None) -> None:
    """Record a human member joining the community."""
    with connect() as conn:
        conn.execute(
            """INSERT INTO group_member_join_events
               (chat_id,member_user_id,username,first_name)
               VALUES (%s,%s,%s,%s)""",
            (int(chat_id), int(member_user_id), username, first_name),
        )


def get_group_activity_summary(chat_id: int, days: int = 7) -> dict[str, int]:
    """Return active members, messages, and new joins for a bounded period."""
    safe_days = max(1, min(int(days), 30))
    with connect() as conn:
        activity = conn.execute(
            """SELECT COUNT(DISTINCT member_user_id)::BIGINT AS active_members,
                      COALESCE(SUM(message_count),0)::BIGINT AS total_messages
               FROM group_member_activity_daily
               WHERE chat_id=%s
                 AND activity_date >= (NOW() AT TIME ZONE 'Asia/Manila')::date - (%s - 1)""",
            (int(chat_id), safe_days),
        ).fetchone()
        joins = conn.execute(
            """SELECT COUNT(*)::BIGINT AS new_members
               FROM group_member_join_events
               WHERE chat_id=%s
                 AND joined_at >= NOW() - (%s * INTERVAL '1 day')""",
            (int(chat_id), safe_days),
        ).fetchone()
    return {**dict(activity), **dict(joins)}


def list_group_activity_top(chat_id: int, days: int = 7,
                            limit: int = 10) -> list[dict[str, Any]]:
    """Return most active members by message count for the selected period."""
    safe_days = max(1, min(int(days), 30))
    safe_limit = max(1, min(int(limit), 20))
    with connect() as conn:
        rows = conn.execute(
            """SELECT member_user_id,MAX(username) AS username,
                      MAX(first_name) AS first_name,
                      SUM(message_count)::BIGINT AS message_count
               FROM group_member_activity_daily
               WHERE chat_id=%s
                 AND activity_date >= (NOW() AT TIME ZONE 'Asia/Manila')::date - (%s - 1)
               GROUP BY member_user_id
               ORDER BY SUM(message_count) DESC,member_user_id
               LIMIT %s""",
            (int(chat_id), safe_days, safe_limit),
        ).fetchall()
    return [dict(row) for row in rows]


def upsert_user(user_id: int, username: str | None, first_name: str | None) -> None:
    with connect() as conn:
        conn.execute(
            """INSERT INTO app_users (telegram_user_id, username, first_name)
               VALUES (%s, %s, %s)
               ON CONFLICT (telegram_user_id) DO UPDATE SET
               username=EXCLUDED.username, first_name=EXCLUDED.first_name, last_seen_at=NOW()""",
            (user_id, username, first_name),
        )


def list_active_plans() -> list[dict[str, Any]]:
    with connect() as conn:
        return list(conn.execute(
            """SELECT code, name, amount_usdt, duration_days, description
               FROM plans WHERE is_active=TRUE ORDER BY sort_order, code"""
        ).fetchall())


def create_order(*, user_id: int, username: str | None, merchant_name: str,
                 resource_link: str, description: str, plan_code: str) -> dict[str, Any]:
    with connect() as conn:
        plan = conn.execute(
            "SELECT code, name, amount_usdt FROM plans WHERE code=%s AND is_active=TRUE",
            (plan_code,),
        ).fetchone()
        if not plan:
            raise ValueError("套餐不存在或已暂停销售。")
        row = conn.execute(
            """INSERT INTO orders
               (user_id, username, merchant_name, resource_link, description,
                plan_code, plan_name, amount_usdt)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
               RETURNING id,user_id,merchant_name,resource_link,description,
                         plan_code,plan_name,amount_usdt,status,created_at""",
            (user_id, username, merchant_name, resource_link, description,
             plan["code"], plan["name"], Decimal(plan["amount_usdt"])),
        ).fetchone()
    return dict(row)


def create_admin_commerce_test_order(*, user_id: int, username: str | None,
                                      merchant_name: str, resource_link: str,
                                      description: str) -> dict[str, Any]:
    """Create a zero-value, isolated admin-only commerce test order; never payable or publishable."""
    with connect() as conn:
        plan = conn.execute(
            """SELECT code FROM plans WHERE is_active=TRUE
               ORDER BY sort_order, code LIMIT 1"""
        ).fetchone()
        if not plan:
            raise ValueError("没有可用于测试订单的有效套餐。")
        row = conn.execute(
            """INSERT INTO orders
               (user_id,username,merchant_name,resource_link,description,
                plan_code,plan_name,amount_usdt,status,payment_network,
                payment_txid,payment_proof_file_id,review_note,is_test_order)
               VALUES (%s,%s,%s,%s,%s,%s,
                       '管理员免费测试（不收款、不发布）',0,'pending_review',
                       'TEST ONLY',NULL,NULL,'ADMIN_COMMERCE_TEST_ONLY',TRUE)
               RETURNING id,user_id,merchant_name,plan_name,amount_usdt,status,
                         payment_network,is_test_order""",
            (user_id, username, merchant_name, resource_link, description, plan["code"]),
        ).fetchone()
        conn.execute(
            """INSERT INTO audit_logs (actor_user_id,action,target_type,target_id,details)
               VALUES (%s,%s,%s,%s,%s)""",
            (user_id, 'create_admin_commerce_test_order', 'test_order', str(row["id"]),
             Jsonb({'simulated': True, 'amount_usdt': 0, 'payable': False, 'published': False})),
        )
    return dict(row)


def create_test_renewal_order(source_order_id: int, admin_user_id: int) -> dict[str, Any] | None:
    """Create an isolated, zero-value cancelled renewal test row for an expired expiry-test order."""
    with connect() as conn:
        source = conn.execute(
            """SELECT * FROM orders
               WHERE id=%s AND status='expired'
                 AND merchant_name='自动下架测试' AND amount_usdt=0""",
            (source_order_id,),
        ).fetchone()
        if not source:
            return None
        plan = conn.execute(
            """SELECT code,name FROM plans
               WHERE code=%s AND is_active=TRUE""",
            (source["plan_code"],),
        ).fetchone()
        if not plan:
            raise ValueError("原套餐已停用，无法完成续费测试。")
        row = conn.execute(
            """INSERT INTO orders
               (user_id,username,merchant_name,resource_link,description,
                plan_code,plan_name,amount_usdt,payment_network,status,
                review_note,renewal_of_order_id,is_test_order)
               VALUES (%s,%s,%s,%s,%s,%s,%s,0,'TEST ONLY','cancelled',
                       'TEST_RENEWAL_SIMULATION_ONLY',%s,TRUE)
               RETURNING id,user_id,merchant_name,plan_name,amount_usdt,status,
                         payment_network,renewal_of_order_id,is_test_order""",
            (admin_user_id, source["username"], source["merchant_name"],
             source["resource_link"], "仅用于验证续费流程；不收款、不发布。",
             plan["code"], "模拟续费测试（" + plan["name"] + "）", source_order_id),
        ).fetchone()
    return dict(row)


def get_test_renewal_order(test_order_id: int) -> dict[str, Any] | None:
    """Fetch only a marked, isolated test-renewal record."""
    with connect() as conn:
        row = conn.execute(
            """SELECT id,merchant_name,plan_name,amount_usdt,status,
                      payment_network,renewal_of_order_id,is_test_order,review_note
               FROM orders
               WHERE id=%s AND is_test_order=TRUE
                 AND review_note='TEST_RENEWAL_SIMULATION_ONLY'""",
            (test_order_id,),
        ).fetchone()
    return dict(row) if row else None


def create_renewal_order(order_id: int, user_id: int,
                        username: str | None = None) -> dict[str, Any]:
    """Create a new payment order only for this user's expired promotion."""
    with connect() as conn:
        source = conn.execute(
            """SELECT * FROM orders
               WHERE id=%s AND user_id=%s AND status='expired' AND is_test_order=FALSE""",
            (order_id, user_id),
        ).fetchone()
        if not source:
            raise ValueError("只能续费属于你的、已经到期的推广订单。")
        pending = conn.execute(
            """SELECT id FROM orders
               WHERE renewal_of_order_id=%s
                 AND status IN ('awaiting_payment','pending_review','approved')
               LIMIT 1""",
            (order_id,),
        ).fetchone()
        if pending:
            raise ValueError(f"该推广已有续费订单 #{pending['id']}，请先完成或处理该订单。")
        plan = conn.execute(
            """SELECT code,name,amount_usdt FROM plans
               WHERE code=%s AND is_active=TRUE""",
            (source["plan_code"],),
        ).fetchone()
        if not plan:
            raise ValueError("原套餐已停止销售，请联系管理员选择其他套餐。")
        row = conn.execute(
            """INSERT INTO orders
               (user_id,username,merchant_name,resource_link,description,
                plan_code,plan_name,amount_usdt,renewal_of_order_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
               RETURNING id,user_id,merchant_name,resource_link,description,
                         plan_code,plan_name,amount_usdt,status,created_at,
                         renewal_of_order_id""",
            (user_id, username or source["username"], source["merchant_name"],
             source["resource_link"], source["description"], plan["code"],
             plan["name"], Decimal(plan["amount_usdt"]), order_id),
        ).fetchone()
    return dict(row)


def cancel_unpaid_order(order_id: int, actor_user_id: int,
                        reason: str) -> dict[str, Any] | None:
    """Atomically cancel an unpaid order and record the admin audit event."""
    with connect() as conn:
        row = conn.execute(
            """UPDATE orders
               SET status='cancelled', review_note=%s, reviewed_by=%s,
                   reviewed_at=NOW(), updated_at=NOW()
               WHERE id=%s AND status='awaiting_payment'
               RETURNING id,user_id,merchant_name,plan_name,amount_usdt,status,
                         renewal_of_order_id""",
            (reason, actor_user_id, order_id),
        ).fetchone()
        if not row:
            return None
        conn.execute(
            """INSERT INTO audit_logs (actor_user_id,action,target_type,target_id,details)
               VALUES (%s,%s,%s,%s,%s)""",
            (actor_user_id, "cancel_unpaid_order", "order", str(order_id),
             Jsonb({"reason": reason, "status": "cancelled"})),
        )
    return dict(row)


def get_order(order_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM orders WHERE id=%s", (order_id,)).fetchone()
    return dict(row) if row else None


def list_user_orders(user_id: int, limit: int = 10) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT id,merchant_name,resource_link,plan_name,amount_usdt,status,
                      payment_txid,created_at,starts_at,expires_at,channel_message_id
               FROM orders WHERE user_id=%s ORDER BY created_at DESC LIMIT %s""",
            (user_id, max(1, min(limit, 30))),
        ).fetchall()
    return list(rows)


def get_user_order(order_id: int, user_id: int) -> dict[str, Any] | None:
    """Fetch one order only when it belongs to the requesting Telegram user."""
    with connect() as conn:
        row = conn.execute(
            """SELECT id,merchant_name,resource_link,description,plan_name,amount_usdt,
                      status,payment_network,payment_txid,created_at,starts_at,expires_at,
                      channel_message_id,review_note
               FROM orders WHERE id=%s AND user_id=%s""",
            (order_id, user_id),
        ).fetchone()
    return dict(row) if row else None


def list_real_orders(limit: int = 30) -> list[dict[str, Any]]:
    """List recent non-test orders for the administrator; never expose proof file IDs."""
    with connect() as conn:
        rows = conn.execute(
            """SELECT id,username,merchant_name,resource_link,plan_name,amount_usdt,
                      status,payment_network,
                      CASE WHEN payment_txid IS NOT NULL AND BTRIM(payment_txid) <> ''
                           THEN TRUE ELSE FALSE END AS has_txid,
                      created_at
               FROM orders
               WHERE NOT is_test_order
               ORDER BY created_at DESC, id DESC
               LIMIT %s""",
            (max(1, min(limit, 100)),),
        ).fetchall()
    return list(rows)


def business_stats() -> dict[str, Any]:
    """Aggregate order and confirmed-revenue metrics for the single administrator."""
    with connect() as conn:
        row = conn.execute(
            """SELECT
                 COUNT(*) FILTER (WHERE NOT is_test_order) AS total_orders,
                 COUNT(*) FILTER (WHERE status='awaiting_payment' AND NOT is_test_order) AS awaiting_payment,
                 COUNT(*) FILTER (WHERE status='pending_review' AND NOT is_test_order) AS pending_review,
                 COUNT(*) FILTER (WHERE status='approved' AND NOT is_test_order) AS approved,
                 COUNT(*) FILTER (WHERE status='rejected' AND NOT is_test_order) AS rejected,
                 COUNT(*) FILTER (WHERE status='expired' AND NOT is_test_order) AS expired,
                 COUNT(*) FILTER (WHERE status='cancelled' AND NOT is_test_order) AS cancelled,
                 COALESCE(SUM(amount_usdt) FILTER (WHERE status IN ('approved','expired') AND NOT is_test_order),0) AS confirmed_usdt,
                 COUNT(*) FILTER (WHERE created_at >= CURRENT_DATE AND NOT is_test_order) AS today_orders,
                 COALESCE(SUM(amount_usdt) FILTER (
                     WHERE status IN ('approved','expired') AND NOT is_test_order AND reviewed_at >= CURRENT_DATE
                 ),0) AS today_confirmed_usdt
               FROM orders"""
        ).fetchone()
    return dict(row or {})


def list_pending_orders(limit: int = 20) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT id,user_id,username,merchant_name,resource_link,description,
                      plan_name,amount_usdt,payment_network,payment_txid,
                      payment_proof_file_id,is_test_order,created_at
               FROM orders WHERE status='pending_review' AND NOT is_test_order
               ORDER BY created_at ASC LIMIT %s""",
            (max(1, min(limit, 100)),),
        ).fetchall()
    return list(rows)


def txid_is_used(txid: str, exclude_order_id: int | None = None) -> bool:
    normalized = txid.strip().lower()
    if not normalized:
        return False
    with connect() as conn:
        if exclude_order_id is None:
            row = conn.execute(
                "SELECT 1 FROM orders WHERE LOWER(BTRIM(payment_txid))=%s LIMIT 1",
                (normalized,),
            ).fetchone()
        else:
            row = conn.execute(
                """SELECT 1 FROM orders
                   WHERE LOWER(BTRIM(payment_txid))=%s AND id<>%s LIMIT 1""",
                (normalized, exclude_order_id),
            ).fetchone()
    return row is not None


def submit_payment_proof(order_id: int, user_id: int, proof_file_id: str,
                         network: str, txid: str | None = None) -> bool:
    try:
        with connect() as conn:
            result = conn.execute(
                """UPDATE orders SET payment_proof_file_id=%s,payment_network=%s,
                          payment_txid=%s,status='pending_review',updated_at=NOW()
                   WHERE id=%s AND user_id=%s AND status='awaiting_payment'""",
                (proof_file_id, network, txid.lower() if txid else None, order_id, user_id),
            )
        return result.rowcount == 1
    except psycopg.errors.UniqueViolation:
        return False


def attach_txid(order_id: int, user_id: int, txid: str) -> bool:
    try:
        with connect() as conn:
            result = conn.execute(
                """UPDATE orders SET payment_txid=%s,updated_at=NOW()
                   WHERE id=%s AND user_id=%s AND status='pending_review'""",
                (txid.lower(), order_id, user_id),
            )
        return result.rowcount == 1
    except psycopg.errors.UniqueViolation:
        return False


def mark_test_order_pending_review(order_id: int) -> dict[str, Any] | None:
    """Move a clearly named test merchant order into review without fake proof or payment."""
    with connect() as conn:
        row = conn.execute(
            """UPDATE orders
               SET is_test_order=TRUE,status='pending_review',
                   payment_network='TEST ONLY',payment_txid=NULL,
                   payment_proof_file_id=NULL,updated_at=NOW()
               WHERE id=%s AND status='awaiting_payment'
                 AND (merchant_name ILIKE %s OR description ILIKE %s)
               RETURNING id,user_id,merchant_name,plan_name,amount_usdt,status""",
            (order_id, "%测试%", "%测试%"),
        ).fetchone()
    return dict(row) if row else None


def review_test_order(order_id: int, reviewer_id: int, approved: bool) -> dict[str, Any] | None:
    """Record a simulated review outcome; this path never publishes an advertisement."""
    status = 'approved' if approved else 'rejected'
    with connect() as conn:
        row = conn.execute(
            """UPDATE orders SET status=%s,review_note=%s,reviewed_by=%s,
                      reviewed_at=NOW(),updated_at=NOW()
               WHERE id=%s AND status='pending_review' AND is_test_order=TRUE
               RETURNING id,user_id,merchant_name,plan_name,amount_usdt,status""",
            (status, '模拟审核通过（未收款、未发布）' if approved else '模拟审核拒绝（未收款、未发布）',
             reviewer_id, order_id),
        ).fetchone()
        if row:
            conn.execute(
                """INSERT INTO audit_logs (actor_user_id,action,target_type,target_id,details)
                   VALUES (%s,%s,%s,%s,%s)""",
                (reviewer_id, 'test_review_approved' if approved else 'test_review_rejected',
                 'test_order', str(order_id), Jsonb({'simulated': True, 'published': False})),
            )
    return dict(row) if row else None


def review_order(order_id: int, reviewer_id: int, approved: bool,
                 note: str = "") -> dict[str, Any] | None:
    status = "approved" if approved else "rejected"
    with connect() as conn:
        row = conn.execute(
            """UPDATE orders SET status=%s,review_note=%s,reviewed_by=%s,
                      reviewed_at=NOW(),updated_at=NOW()
               WHERE id=%s AND status='pending_review' AND is_test_order=FALSE
                 AND (%s=FALSE OR (
                     payment_txid IS NOT NULL AND BTRIM(payment_txid) <> ''
                     AND payment_proof_file_id IS NOT NULL
                     AND payment_network IS NOT NULL AND BTRIM(payment_network) <> ''
                 ))
               RETURNING *""",
            (status, note, reviewer_id, order_id, approved),
        ).fetchone()
    return dict(row) if row else None


def record_published_ad(order_id: int, message_id: int, duration_days: int) -> None:
    with connect() as conn:
        updated = conn.execute(
            """UPDATE orders SET channel_message_id=%s,starts_at=NOW(),
                 expires_at=CASE WHEN %s>0 THEN NOW()+(%s*INTERVAL '1 day') ELSE NULL END,
                 updated_at=NOW()
               WHERE id=%s AND status='approved' AND is_test_order=FALSE""",
            (message_id, duration_days, duration_days, order_id),
        )
        if updated.rowcount != 1:
            raise ValueError("只有真实且已批准的订单才能发布正式广告。")
        conn.execute(
            """INSERT INTO advertisements (order_id,channel_message_id,status,starts_at,expires_at)
               SELECT id,%s,'published',starts_at,expires_at
               FROM orders WHERE id=%s AND status='approved' AND is_test_order=FALSE
               ON CONFLICT (order_id) DO UPDATE SET channel_message_id=EXCLUDED.channel_message_id,
                 status='published',starts_at=EXCLUDED.starts_at,expires_at=EXCLUDED.expires_at""",
            (message_id, order_id),
        )


def create_expiry_test_ad(user_id: int, message_id: int, duration_seconds: int = 90) -> int:
    """Create a clearly marked, zero-value test order/ad for expiry scheduler verification."""
    if duration_seconds < 30 or duration_seconds > 600:
        raise ValueError("测试广告时长必须在30至600秒之间。")
    with connect() as conn:
        row = conn.execute(
            """INSERT INTO orders
                   (user_id, merchant_name, resource_link, description,
                    plan_code, plan_name, amount_usdt, status, channel_message_id,
                    starts_at, expires_at, is_test_order)
               VALUES
                   (%s, '自动下架测试', 'https://t.me/sou261315',
                    '系统测试消息；非真实商家订单，不涉及付款。',
                    'category_7d', '自动下架测试（90秒）', 0,
                    'approved', %s, NOW(),
                    NOW() + (%s * INTERVAL '1 second'), TRUE)
               RETURNING id, starts_at, expires_at""",
            (user_id, message_id, duration_seconds),
        ).fetchone()
        conn.execute(
            """INSERT INTO advertisements
                   (order_id, channel_message_id, status, starts_at, expires_at)
               VALUES (%s, %s, 'published', %s, %s)""",
            (row["id"], message_id, row["starts_at"], row["expires_at"]),
        )
    return int(row["id"])



def create_reminder_test_case(admin_user_id: int) -> dict[str, Any]:
    """Create a private reminder test case due within 24 hours, not a commercial order."""
    with connect() as conn:
        row = conn.execute(
            """INSERT INTO reminder_test_cases (admin_user_id, expires_at)
               VALUES (%s, NOW() + INTERVAL '12 hours')
               RETURNING id,admin_user_id,merchant_name,expires_at""",
            (admin_user_id,),
        ).fetchone()
    return dict(row)


def list_orders_due_for_reminder(limit: int = 100) -> list[dict[str, Any]]:
    """Return real due orders plus isolated admin-only reminder test cases."""
    with connect() as conn:
        rows = conn.execute(
            """SELECT id,user_id,merchant_name,expires_at,FALSE AS is_test
               FROM orders
               WHERE status='approved'
                 AND amount_usdt > 0
                 AND NOT is_test_order
                 AND merchant_name <> '自动下架测试'
                 AND expires_at > NOW()
                 AND expires_at <= NOW() + INTERVAL '24 hours'
                 AND expiry_reminder_sent_at IS NULL
               UNION ALL
               SELECT -id AS id,admin_user_id AS user_id,merchant_name,expires_at,
                      TRUE AS is_test
               FROM reminder_test_cases
               WHERE expires_at > NOW()
                 AND expires_at <= NOW() + INTERVAL '24 hours'
                 AND reminder_sent_at IS NULL
               ORDER BY expires_at ASC
               LIMIT %s""",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def mark_expiry_reminder_sent(order_id: int) -> bool:
    with connect() as conn:
        if order_id < 0:
            result = conn.execute(
                """UPDATE reminder_test_cases SET reminder_sent_at=NOW()
                   WHERE id=%s AND reminder_sent_at IS NULL""",
                (-order_id,),
            )
        else:
            result = conn.execute(
                """UPDATE orders SET expiry_reminder_sent_at=NOW(),updated_at=NOW()
                   WHERE id=%s AND status='approved'
                     AND expiry_reminder_sent_at IS NULL""",
                (order_id,),
            )
    return result.rowcount == 1


def cleanup_reminder_test_cases(admin_user_id: int) -> int:
    with connect() as conn:
        result = conn.execute(
            """DELETE FROM reminder_test_cases WHERE admin_user_id=%s""",
            (admin_user_id,),
        )
    return result.rowcount



def list_expired_ads(limit: int = 50) -> list[dict[str, Any]]:
    """Return published ads whose expiry time has passed."""
    with connect() as conn:
        rows = conn.execute(
            """SELECT order_id, channel_message_id, expires_at
               FROM advertisements
               WHERE status='published'
                 AND expires_at IS NOT NULL
                 AND expires_at <= NOW()
                 AND channel_message_id IS NOT NULL
               ORDER BY expires_at ASC
               LIMIT %s""",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def mark_ad_expired(order_id: int) -> None:
    """Mark an expired ad and its approved order after Telegram deletion succeeds."""
    with connect() as conn:
        conn.execute(
            """UPDATE advertisements
               SET status='expired'
               WHERE order_id=%s AND status='published'""",
            (order_id,),
        )
        conn.execute(
            """UPDATE orders
               SET status='expired', updated_at=NOW()
               WHERE id=%s AND status='approved'""",
            (order_id,),
        )



def list_expired_orders_pending_notice(limit: int = 50) -> list[dict[str, Any]]:
    """Return expired paid orders whose post-removal renewal notice is not sent."""
    with connect() as conn:
        rows = conn.execute(
            """SELECT o.id,o.user_id,o.merchant_name,o.plan_name,o.updated_at
               FROM orders o
               JOIN advertisements a ON a.order_id=o.id
               WHERE o.status='expired' AND a.status='expired'
                 AND o.amount_usdt > 0 AND NOT o.is_test_order
                 AND o.expiry_notice_sent_at IS NULL
               ORDER BY o.updated_at ASC
               LIMIT %s""",
            (max(1, min(limit, 100)),),
        ).fetchall()
    return [dict(row) for row in rows]


def mark_expiry_notice_sent(order_id: int) -> bool:
    with connect() as conn:
        result = conn.execute(
            """UPDATE orders SET expiry_notice_sent_at=NOW(),updated_at=NOW()
               WHERE id=%s AND status='expired' AND expiry_notice_sent_at IS NULL""",
            (order_id,),
        )
    return result.rowcount == 1


def write_audit_log(actor_user_id: int, action: str, target_type: str,
                    target_id: str, details: dict[str, Any] | None = None) -> None:
    with connect() as conn:
        conn.execute(
            """INSERT INTO audit_logs (actor_user_id,action,target_type,target_id,details)
               VALUES (%s,%s,%s,%s,%s)""",
            (actor_user_id, action, target_type, target_id, Jsonb(details or {})),
        )


def submit_resource(*, category: str, name: str, link: str, description: str,
                    user_id: int) -> dict[str, Any]:
    """Create a pending public resource submission; it is never published here."""
    with connect() as conn:
        category_row = conn.execute(
            """INSERT INTO categories (name, is_active)
               VALUES (%s, TRUE)
               ON CONFLICT (name) DO UPDATE SET is_active=TRUE
               RETURNING id""",
            (category,),
        ).fetchone()
        duplicate = conn.execute(
            """SELECT id,status FROM resources
               WHERE LOWER(BTRIM(link))=LOWER(BTRIM(%s))
                 AND status IN ('pending','approved')
               LIMIT 1""",
            (link,),
        ).fetchone()
        if duplicate:
            raise ValueError(f"该链接已提交或已收录（资源申请编号 #{duplicate['id']}，状态：{duplicate['status']}）。")
        row = conn.execute(
            """INSERT INTO resources
               (category_id,name,link,description,status,created_by)
               VALUES (%s,%s,%s,%s,'pending',%s)
               RETURNING id,category_id,directory_id,name,link,description,status,created_by,created_at""",
            (category_row["id"], name, link, description, user_id),
        ).fetchone()
        conn.execute(
            """INSERT INTO audit_logs (actor_user_id,action,target_type,target_id,details)
               VALUES (%s,'submit_resource','resource',%s,%s)""",
            (user_id, str(row["id"]), Jsonb({"category": category, "name": name, "link": link})),
        )
        conn.execute(
            """INSERT INTO resource_review_events
               (resource_id,directory_id,actor_user_id,action,note)
               VALUES (%s,NULL,%s,'submitted','用户提交待审核')""",
            (row["id"], user_id),
        )
    result = dict(row)
    result["category"] = category
    return result


def list_pending_resources(limit: int = 30) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT r.id,r.name,r.link,r.description,r.status,r.created_by,r.created_at,
                      c.name AS category
               FROM resources r
               JOIN categories c ON c.id=r.category_id
               WHERE r.status='pending'
               ORDER BY r.created_at ASC
               LIMIT %s""",
            (max(1, min(limit, 100)),),
        ).fetchall()
    return [dict(row) for row in rows]


def review_resource_submission(resource_id: int, reviewer_id: int, approved: bool,
                               reason: str = "") -> dict[str, Any] | None:
    status = "approved" if approved else "rejected"
    with connect() as conn:
        row = conn.execute(
            """UPDATE resources
               SET status=%s,review_note=%s,reviewed_by=%s,reviewed_at=NOW(),updated_at=NOW()
               WHERE id=%s AND status='pending'
               RETURNING id,category_id,name,link,description,status,created_by,created_at""",
            (status, reason[:500], reviewer_id, resource_id),
        ).fetchone()
        if not row:
            return None
        category = conn.execute(
            "SELECT name FROM categories WHERE id=%s",
            (row["category_id"],),
        ).fetchone()
        conn.execute(
            """INSERT INTO audit_logs (actor_user_id,action,target_type,target_id,details)
               VALUES (%s,%s,'resource',%s,%s)""",
            (reviewer_id, "approve_resource" if approved else "reject_resource",
             str(resource_id), Jsonb({"status": status, "reason": reason[:500]})),
        )
        conn.execute(
            """INSERT INTO resource_review_events
               (resource_id,directory_id,actor_user_id,action,note)
               VALUES (%s,%s,%s,%s,%s)""",
            (resource_id, row.get("directory_id"), reviewer_id,
             "approved" if approved else "rejected", reason[:500]),
        )
    result = dict(row)
    result["category"] = category["name"] if category else "未分类"
    return result


def list_approved_resources(limit: int = 1000) -> list[dict[str, Any]]:
    """Load approved community resources so the JSON directory can be rebuilt after redeploys."""
    with connect() as conn:
        rows = conn.execute(
            """SELECT r.id,r.name,r.link,r.description,c.name AS category,
                      r.directory_id::text AS directory_id
               FROM resources r
               JOIN categories c ON c.id=r.category_id
               WHERE r.status='approved'
               ORDER BY r.created_at ASC
               LIMIT %s""",
            (max(1, min(limit, 5000)),),
        ).fetchall()
    return [dict(row) for row in rows]


def list_directory_resources(limit: int = 5000) -> list[dict[str, Any]]:
    """Return approved resources and previously published rows now disabled/removed."""
    with connect() as conn:
        rows = conn.execute(
            """SELECT r.id,r.name,r.link,r.description,c.name AS category,
                      r.directory_id::text AS directory_id,r.status
               FROM resources r
               JOIN categories c ON c.id=r.category_id
               WHERE r.status='approved'
                  OR (r.status IN ('disabled','rejected') AND r.directory_id IS NOT NULL)
               ORDER BY r.created_at ASC
               LIMIT %s""",
            (max(1, min(limit, 5000)),),
        ).fetchall()
    return [dict(row) for row in rows]


def set_resource_directory_id_by_link(link: str, directory_id: int) -> None:
    with connect() as conn:
        conn.execute(
            """UPDATE resources SET directory_id=%s,updated_at=NOW()
               WHERE LOWER(BTRIM(link))=LOWER(BTRIM(%s))
                 AND status IN ('approved','disabled')""",
            (directory_id, link),
        )


def list_disabled_resources(limit: int = 1000) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT r.id,r.name,r.link,r.description,c.name AS category,
                      COALESCE(r.directory_id,r.id)::text AS directory_id
               FROM resources r
               JOIN categories c ON c.id=r.category_id
               WHERE r.status='disabled'
               ORDER BY r.created_at ASC LIMIT %s""",
            (max(1, min(limit, 5000)),),
        ).fetchall()
    return [dict(row) for row in rows]


def update_approved_resource_by_link(old_link: str, *, category: str, name: str,
                                     link: str, description: str,
                                     reviewer_id: int) -> bool:
    """Update a previously approved/disabled community resource and audit the change."""
    with connect() as conn:
        category_row = conn.execute(
            """INSERT INTO categories (name, is_active)
               VALUES (%s, TRUE)
               ON CONFLICT (name) DO UPDATE SET is_active=TRUE
               RETURNING id""",
            (category,),
        ).fetchone()
        duplicate = conn.execute(
            """SELECT id FROM resources
               WHERE LOWER(BTRIM(link))=LOWER(BTRIM(%s))
                 AND LOWER(BTRIM(link))<>LOWER(BTRIM(%s))
                 AND status IN ('pending','approved')
               LIMIT 1""",
            (link, old_link),
        ).fetchone()
        if duplicate:
            raise ValueError("新链接已被其他待审核或已收录资源使用。")
        row = conn.execute(
            """UPDATE resources
               SET category_id=%s,name=%s,link=%s,description=%s,updated_at=NOW()
               WHERE LOWER(BTRIM(link))=LOWER(BTRIM(%s))
                 AND status IN ('approved','disabled')
               RETURNING id,status""",
            (category_row["id"], name, link, description, old_link),
        ).fetchone()
        if not row:
            return False
        conn.execute(
            """INSERT INTO audit_logs (actor_user_id,action,target_type,target_id,details)
               VALUES (%s,'edit_resource','resource',%s,%s)""",
            (reviewer_id, str(row["id"]), Jsonb({
                "old_link": old_link, "new_link": link, "category": category, "name": name
            })),
        )
    return True


def set_resource_status_by_link(link: str, status: str, reviewer_id: int) -> bool:
    """Enable or disable a submitted resource, retaining its database record."""
    if status not in {"approved", "disabled"}:
        raise ValueError("资源状态只能设置为 approved 或 disabled。")
    with connect() as conn:
        row = conn.execute(
            """UPDATE resources SET status=%s,updated_at=NOW(),reviewed_by=%s,reviewed_at=NOW()
               WHERE LOWER(BTRIM(link))=LOWER(BTRIM(%s))
                 AND status IN ('approved','disabled')
               RETURNING id""",
            (status, reviewer_id, link),
        ).fetchone()
        if not row:
            return False
        conn.execute(
            """INSERT INTO audit_logs (actor_user_id,action,target_type,target_id,details)
               VALUES (%s,%s,'resource',%s,%s)""",
            (reviewer_id, "publish_resource" if status == "approved" else "unpublish_resource",
             str(row["id"]), Jsonb({"link": link, "status": status})),
        )
        conn.execute(
            """INSERT INTO resource_review_events
               (resource_id,directory_id,actor_user_id,action,note)
               SELECT id,directory_id,%s,%s,%s FROM resources WHERE id=%s""",
            (reviewer_id, "restored" if status == "approved" else "disabled",
             "管理员调整资源上架状态", row["id"]),
        )
    return True


def delete_resource_by_link(link: str, reviewer_id: int) -> bool:
    """Remove a resource from public use while retaining its review/audit history."""
    with connect() as conn:
        row = conn.execute(
            """UPDATE resources
               SET status='rejected',review_note='管理员从公开目录永久移除',
                   reviewed_by=%s,reviewed_at=NOW(),updated_at=NOW()
               WHERE LOWER(BTRIM(link))=LOWER(BTRIM(%s))
                 AND status IN ('approved','disabled')
               RETURNING id,name,directory_id""",
            (reviewer_id, link),
        ).fetchone()
        if not row:
            return False
        conn.execute(
            """INSERT INTO audit_logs (actor_user_id,action,target_type,target_id,details)
               VALUES (%s,'delete_resource','resource',%s,%s)""",
            (reviewer_id, str(row["id"]), Jsonb({"link": link, "name": row["name"], "soft_removed": True})),
        )
        conn.execute(
            """INSERT INTO resource_review_events
               (resource_id,directory_id,actor_user_id,action,note)
               VALUES (%s,%s,%s,'rejected','管理员从公开目录永久移除')""",
            (row["id"], row["directory_id"], reviewer_id),
        )
    return True


def record_resource_click(directory_id: str, name: str, category: str,
                         telegram_user_id: int) -> dict[str, Any]:
    """Count a deduplicated click and record rate anomalies for admin review."""
    resource_id = str(directory_id)
    user_id = int(telegram_user_id)
    clean_name = name[:200]
    clean_category = category[:100]
    anomalies: list[dict[str, Any]] = []
    with connect() as conn:
        accepted = conn.execute(
            """INSERT INTO resource_click_dedupe
                   (telegram_user_id,directory_id,last_clicked_at)
               VALUES (%s,%s,NOW())
               ON CONFLICT (telegram_user_id,directory_id) DO UPDATE SET
                   last_clicked_at=NOW()
               WHERE resource_click_dedupe.last_clicked_at <= NOW() - INTERVAL '10 minutes'
               RETURNING telegram_user_id""",
            (user_id, resource_id),
        ).fetchone()
        if not accepted:
            return {"recorded": False, "anomalies": []}

        conn.execute(
            """INSERT INTO resource_click_stats (directory_id,name,category,clicks)
               VALUES (%s,%s,%s,1)
               ON CONFLICT (directory_id) DO UPDATE SET
                 name=EXCLUDED.name, category=EXCLUDED.category,
                 clicks=resource_click_stats.clicks+1, updated_at=NOW()""",
            (resource_id, clean_name, clean_category),
        )
        conn.execute(
            """INSERT INTO resource_click_daily
                   (directory_id,click_date,name,category,clicks)
               VALUES (%s,(NOW() AT TIME ZONE 'Asia/Manila')::date,%s,%s,1)
               ON CONFLICT (directory_id,click_date) DO UPDATE SET
                 name=EXCLUDED.name, category=EXCLUDED.category,
                 clicks=resource_click_daily.clicks+1, updated_at=NOW()""",
            (resource_id, clean_name, clean_category),
        )
        conn.execute(
            """INSERT INTO resource_click_events (telegram_user_id,directory_id)
               VALUES (%s,%s)""",
            (user_id, resource_id),
        )
        # Keep the event table bounded while preserving a 30-day investigation window.
        conn.execute(
            "DELETE FROM resource_click_events WHERE created_at < NOW() - INTERVAL '30 days'"
        )

        user_activity = conn.execute(
            """SELECT COUNT(DISTINCT directory_id) AS count
               FROM resource_click_events
               WHERE telegram_user_id=%s
                 AND created_at >= NOW() - INTERVAL '10 minutes'""",
            (user_id,),
        ).fetchone()
        user_count = int(user_activity["count"])
        if user_count >= 8:
            state = conn.execute(
                """INSERT INTO resource_click_anomaly_state
                       (anomaly_type,entity_key,last_alert_at)
                   VALUES ('user_multi_resource',%s,NOW())
                   ON CONFLICT (anomaly_type,entity_key) DO UPDATE SET
                       last_alert_at=NOW()
                   WHERE resource_click_anomaly_state.last_alert_at <= NOW() - INTERVAL '30 minutes'
                   RETURNING anomaly_type""",
                (str(user_id),),
            ).fetchone()
            if state:
                details = {"telegram_user_id": user_id, "distinct_resources": user_count}
                conn.execute(
                    """INSERT INTO resource_click_anomalies
                       (anomaly_type,entity_key,observed_count,threshold_count,window_minutes,details)
                       VALUES ('user_multi_resource',%s,%s,8,10,%s)""",
                    (str(user_id), user_count, Jsonb(details)),
                )
                anomalies.append({"type": "user_multi_resource", "count": user_count})

        resource_activity = conn.execute(
            """SELECT COUNT(*) AS count
               FROM resource_click_events
               WHERE directory_id=%s
                 AND created_at >= NOW() - INTERVAL '5 minutes'""",
            (resource_id,),
        ).fetchone()
        resource_count = int(resource_activity["count"])
        if resource_count >= 30:
            state = conn.execute(
                """INSERT INTO resource_click_anomaly_state
                       (anomaly_type,entity_key,last_alert_at)
                   VALUES ('resource_spike',%s,NOW())
                   ON CONFLICT (anomaly_type,entity_key) DO UPDATE SET
                       last_alert_at=NOW()
                   WHERE resource_click_anomaly_state.last_alert_at <= NOW() - INTERVAL '30 minutes'
                   RETURNING anomaly_type""",
                (resource_id,),
            ).fetchone()
            if state:
                details = {"directory_id": resource_id, "name": clean_name, "category": clean_category}
                conn.execute(
                    """INSERT INTO resource_click_anomalies
                       (anomaly_type,entity_key,observed_count,threshold_count,window_minutes,details)
                       VALUES ('resource_spike',%s,%s,30,5,%s)""",
                    (resource_id, resource_count, Jsonb(details)),
                )
                anomalies.append({"type": "resource_spike", "count": resource_count})

    return {"recorded": True, "anomalies": anomalies}


def list_resource_click_anomalies(limit: int = 30) -> list[dict[str, Any]]:
    """Return recent click anomaly records for the administrator."""
    with connect() as conn:
        rows = conn.execute(
            """SELECT id,anomaly_type,entity_key,observed_count,threshold_count,
                      window_minutes,details,
                      TO_CHAR(created_at AT TIME ZONE 'Asia/Manila',
                              'YYYY-MM-DD HH24:MI:SS') AS created_at_local
               FROM resource_click_anomalies
               ORDER BY created_at DESC
               LIMIT %s""",
            (max(1, min(limit, 100)),),
        ).fetchall()
    return [dict(row) for row in rows]




def list_resource_quality_scores(directory_ids: list[str]) -> list[dict[str, Any]]:
    """Calculate relative 0-100 engagement scores for the supplied active resources."""
    ids = list(dict.fromkeys(str(value) for value in directory_ids if str(value).strip()))
    if not ids:
        return []
    with connect() as conn:
        rows = conn.execute(
            """WITH selected AS (
                   SELECT UNNEST(%s::text[]) AS directory_id
               ),
               daily AS (
                   SELECT directory_id, SUM(clicks)::BIGINT AS clicks_7d
                   FROM resource_click_daily
                   WHERE click_date >= (NOW() AT TIME ZONE 'Asia/Manila')::date - 6
                     AND click_date <= (NOW() AT TIME ZONE 'Asia/Manila')::date
                   GROUP BY directory_id
               ),
               visitors AS (
                   SELECT directory_id, COUNT(DISTINCT telegram_user_id)::BIGINT AS visitors_7d
                   FROM resource_click_events
                   WHERE created_at >= NOW() - INTERVAL '7 days'
                   GROUP BY directory_id
               ),
               metrics AS (
                   SELECT selected.directory_id,
                          COALESCE(daily.clicks_7d,0)::BIGINT AS clicks_7d,
                          COALESCE(visitors.visitors_7d,0)::BIGINT AS visitors_7d,
                          (COALESCE(visitors.visitors_7d,0) * 0.7
                           + COALESCE(daily.clicks_7d,0) * 0.3)::NUMERIC AS raw_score
                   FROM selected
                   LEFT JOIN daily USING (directory_id)
                   LEFT JOIN visitors USING (directory_id)
               ),
               maximum AS (SELECT GREATEST(MAX(raw_score),1) AS max_score FROM metrics)
               SELECT metrics.directory_id, metrics.clicks_7d, metrics.visitors_7d,
                      ROUND(100 * metrics.raw_score / maximum.max_score)::INTEGER AS score
               FROM metrics CROSS JOIN maximum
               ORDER BY score DESC, visitors_7d DESC, clicks_7d DESC, directory_id
            """,
            (ids,),
        ).fetchall()
    return [dict(row) for row in rows]


def list_popular_resources(limit: int = 20) -> list[dict[str, Any]]:
    """Return lifetime click totals."""
    with connect() as conn:
        rows = conn.execute(
            """SELECT directory_id,name,category,clicks,updated_at
               FROM resource_click_stats
               ORDER BY clicks DESC, updated_at DESC, name ASC
               LIMIT %s""",
            (max(1, min(limit, 100)),),
        ).fetchall()
    return [dict(row) for row in rows]


def list_daily_popular_resources(limit: int = 20) -> list[dict[str, Any]]:
    """Return click totals for the current calendar day in Asia/Manila."""
    with connect() as conn:
        rows = conn.execute(
            """SELECT directory_id,name,category,clicks,updated_at
               FROM resource_click_daily
               WHERE click_date=(NOW() AT TIME ZONE 'Asia/Manila')::date
               ORDER BY clicks DESC, updated_at DESC, name ASC
               LIMIT %s""",
            (max(1, min(limit, 1000)),),
        ).fetchall()
    return [dict(row) for row in rows]

# Phase 4: user feedback and resource reports. These tables are additive and do
# not alter existing resource, click, order, or payment records.
def save_resource_feedback(directory_id: str, telegram_user_id: int,
                           rating: int, comment: str = "") -> dict[str, Any]:
    if not 1 <= int(rating) <= 5:
        raise ValueError("评分必须在1至5星之间。")
    with connect() as conn:
        row = conn.execute(
            """INSERT INTO resource_feedback
                   (directory_id,telegram_user_id,rating,comment)
               VALUES (%s,%s,%s,%s)
               ON CONFLICT (directory_id,telegram_user_id) DO UPDATE SET
                   rating=EXCLUDED.rating,
                   comment=CASE WHEN EXCLUDED.comment <> '' THEN EXCLUDED.comment
                                ELSE resource_feedback.comment END,
                   updated_at=NOW()
               RETURNING id,directory_id,telegram_user_id,rating,comment,created_at,updated_at""",
            (str(directory_id), int(telegram_user_id), int(rating), str(comment)[:500]),
        ).fetchone()
    return dict(row)


def update_resource_feedback_comment(directory_id: str, telegram_user_id: int,
                                     comment: str) -> bool:
    with connect() as conn:
        row = conn.execute(
            """UPDATE resource_feedback SET comment=%s,updated_at=NOW()
               WHERE directory_id=%s AND telegram_user_id=%s RETURNING id""",
            (str(comment)[:500], str(directory_id), int(telegram_user_id)),
        ).fetchone()
    return bool(row)


def create_resource_report(directory_id: str, reporter_user_id: int,
                           reason_code: str) -> dict[str, Any]:
    allowed = {"broken_link", "scam", "fake", "spam", "illegal", "other"}
    if reason_code not in allowed:
        raise ValueError("举报原因无效。")
    with connect() as conn:
        existing = conn.execute(
            """SELECT id,directory_id,reporter_user_id,reason_code,details,status,created_at
               FROM resource_reports
               WHERE directory_id=%s AND reporter_user_id=%s
                 AND status IN ('pending','in_review')
               ORDER BY created_at DESC LIMIT 1""",
            (str(directory_id), int(reporter_user_id)),
        ).fetchone()
        if existing:
            result = dict(existing)
            result["duplicate"] = True
            return result
        row = conn.execute(
            """INSERT INTO resource_reports
                   (directory_id,reporter_user_id,reason_code)
               VALUES (%s,%s,%s)
               RETURNING id,directory_id,reporter_user_id,reason_code,details,status,created_at""",
            (str(directory_id), int(reporter_user_id), reason_code),
        ).fetchone()
        conn.execute(
            """INSERT INTO audit_logs (actor_user_id,action,target_type,target_id,details)
               VALUES (%s,'submit_resource_report','resource_report',%s,%s)""",
            (int(reporter_user_id), str(row["id"]),
             Jsonb({"directory_id": str(directory_id), "reason_code": reason_code})),
        )
    result = dict(row)
    result["duplicate"] = False
    return result


def update_resource_report_details(report_id: int, reporter_user_id: int,
                                   details: str) -> bool:
    with connect() as conn:
        row = conn.execute(
            """UPDATE resource_reports SET details=%s,updated_at=NOW()
               WHERE id=%s AND reporter_user_id=%s AND status='pending'
               RETURNING id""",
            (str(details)[:1000], int(report_id), int(reporter_user_id)),
        ).fetchone()
    return bool(row)


def list_resource_reports(status: str = "pending", limit: int = 30) -> list[dict[str, Any]]:
    allowed = {"pending", "in_review", "resolved", "dismissed", "all"}
    if status not in allowed:
        raise ValueError("举报状态筛选无效。")
    with connect() as conn:
        if status == "all":
            rows = conn.execute(
                """SELECT id,directory_id,reporter_user_id,reason_code,details,status,
                          reviewed_by,review_note,created_at,updated_at,resolved_at
                   FROM resource_reports ORDER BY created_at DESC LIMIT %s""",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT id,directory_id,reporter_user_id,reason_code,details,status,
                          reviewed_by,review_note,created_at,updated_at,resolved_at
                   FROM resource_reports WHERE status=%s
                   ORDER BY created_at ASC LIMIT %s""",
                (status, max(1, min(int(limit), 100))),
            ).fetchall()
    return [dict(row) for row in rows]


def get_resource_report(report_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            """SELECT id,directory_id,reporter_user_id,reason_code,details,status,
                      reviewed_by,review_note,created_at,updated_at,resolved_at
               FROM resource_reports WHERE id=%s""",
            (int(report_id),),
        ).fetchone()
    return dict(row) if row else None


def resolve_resource_report(report_id: int, reviewer_id: int,
                            status: str, note: str = "") -> dict[str, Any] | None:
    if status not in {"resolved", "dismissed", "in_review"}:
        raise ValueError("处理状态无效。")
    with connect() as conn:
        row = conn.execute(
            """UPDATE resource_reports
               SET status=%s,reviewed_by=%s,review_note=%s,updated_at=NOW(),
                   resolved_at=CASE WHEN %s IN ('resolved','dismissed') THEN NOW()
                                    ELSE NULL END
               WHERE id=%s AND status IN ('pending','in_review')
               RETURNING id,directory_id,reporter_user_id,reason_code,details,status,
                         reviewed_by,review_note,created_at,updated_at,resolved_at""",
            (status, int(reviewer_id), str(note)[:500], status, int(report_id)),
        ).fetchone()
        if not row:
            return None
        conn.execute(
            """INSERT INTO audit_logs (actor_user_id,action,target_type,target_id,details)
               VALUES (%s,'review_resource_report','resource_report',%s,%s)""",
            (int(reviewer_id), str(report_id),
             Jsonb({"status": status, "note": str(note)[:500]})),
        )
    return dict(row)


def list_resource_feedback(directory_id: str | None = None,
                            limit: int = 30) -> list[dict[str, Any]]:
    with connect() as conn:
        if directory_id is None:
            rows = conn.execute(
                """SELECT directory_id,telegram_user_id,rating,comment,created_at,updated_at
                   FROM resource_feedback ORDER BY updated_at DESC LIMIT %s""",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT directory_id,telegram_user_id,rating,comment,created_at,updated_at
                   FROM resource_feedback WHERE directory_id=%s
                   ORDER BY updated_at DESC LIMIT %s""",
                (str(directory_id), max(1, min(int(limit), 100))),
            ).fetchall()
    return [dict(row) for row in rows]


def list_resource_feedback_summary(limit: int = 30) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT directory_id,COUNT(*)::BIGINT AS rating_count,
                      ROUND(AVG(rating)::NUMERIC,2) AS average_rating,
                      COUNT(*) FILTER (WHERE rating <= 2)::BIGINT AS low_ratings
               FROM resource_feedback
               GROUP BY directory_id
               ORDER BY average_rating DESC,rating_count DESC,directory_id
               LIMIT %s""",
            (max(1, min(int(limit), 100)),),
        ).fetchall()
    return [dict(row) for row in rows]


def resource_feedback_stats() -> dict[str, Any]:
    with connect() as conn:
        feedback = conn.execute(
            """SELECT COUNT(*)::BIGINT AS total_feedback,
                      COALESCE(ROUND(AVG(rating)::NUMERIC,2),0) AS average_rating,
                      COUNT(*) FILTER (WHERE created_at >= NOW()-INTERVAL '7 days')::BIGINT AS feedback_7d
               FROM resource_feedback"""
        ).fetchone()
        reports = conn.execute(
            """SELECT COUNT(*)::BIGINT AS total_reports,
                      COUNT(*) FILTER (WHERE status='pending')::BIGINT AS pending_reports,
                      COUNT(*) FILTER (WHERE status='in_review')::BIGINT AS in_review_reports,
                      COUNT(*) FILTER (WHERE status='resolved')::BIGINT AS resolved_reports,
                      COUNT(*) FILTER (WHERE status='dismissed')::BIGINT AS dismissed_reports
               FROM resource_reports"""
        ).fetchone()
    return {**dict(feedback), **dict(reports)}

# Phase 5-7: safe link-health history. A failed check never changes resource status.
def record_resource_link_check(directory_id: str, checked_url: str, result: str,
                               http_status: int | None = None,
                               error_summary: str = "") -> None:
    if result not in {"reachable", "unreachable", "unknown", "blocked", "error"}:
        raise ValueError("Invalid link-check result.")
    directory_text = str(directory_id).strip()
    resource_id = None
    if directory_text.isdigit():
        with connect() as conn:
            row = conn.execute(
                """SELECT id FROM resources
                   WHERE directory_id=%s
                      OR (directory_id IS NULL AND LOWER(BTRIM(link))=LOWER(BTRIM(%s)))
                   ORDER BY CASE WHEN directory_id=%s THEN 0 ELSE 1 END
                   LIMIT 1""",
                (int(directory_text), checked_url, int(directory_text)),
            ).fetchone()
            resource_id = row["id"] if row else None
            conn.execute(
                """INSERT INTO resource_link_checks
                   (resource_id,directory_id,checked_url,result,http_status,error_summary)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (resource_id, int(directory_text), checked_url, result,
                 http_status, str(error_summary)[:240]),
            )
            if resource_id is not None:
                conn.execute(
                    """UPDATE resources SET link_last_checked_at=NOW(),link_health=%s
                       WHERE id=%s""",
                    (result, resource_id),
                )
    else:
        with connect() as conn:
            conn.execute(
                """INSERT INTO resource_link_checks
                   (checked_url,result,http_status,error_summary)
                   VALUES (%s,%s,%s,%s)""",
                (checked_url, result, http_status, str(error_summary)[:240]),
            )


def list_recent_resource_link_checks(limit: int = 30) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT directory_id,checked_url,result,http_status,error_summary,checked_at
               FROM (
                 SELECT directory_id,checked_url,result,http_status,error_summary,checked_at,
                        ROW_NUMBER() OVER (
                          PARTITION BY directory_id,checked_url ORDER BY checked_at DESC
                        ) AS row_number
                 FROM resource_link_checks
               ) latest
               WHERE row_number=1
               ORDER BY checked_at DESC
               LIMIT %s""",
            (max(1, min(int(limit), 100)),),
        ).fetchall()
    return [dict(row) for row in rows]

# Weighted recommendation ranking using recent engagement and user feedback.
def list_recommendation_scores(directory_ids: list[str],
                              featured_ids: list[str] | None = None) -> list[dict[str, Any]]:
    ids = list(dict.fromkeys(str(value) for value in directory_ids if str(value).strip()))
    if not ids:
        return []
    featured = {str(value) for value in (featured_ids or [])}
    with connect() as conn:
        setting = conn.execute(
            "SELECT setting_value FROM recommendation_settings WHERE setting_key='weights'"
        ).fetchone()
        weights = dict(setting["setting_value"]) if setting and isinstance(setting["setting_value"], dict) else {}
        click_7d_weight = float(weights.get("click_7d", 1.0))
        click_30d_weight = float(weights.get("click_30d", 0.25))
        rating_avg_weight = float(weights.get("rating_avg", 2.0))
        rating_count_weight = float(weights.get("rating_count", 0.5))
        featured_weight = float(weights.get("featured", 10.0))
        rows = conn.execute(
            """WITH selected AS (SELECT UNNEST(%s::text[]) AS directory_id),
               clicks AS (
                 SELECT directory_id,
                   SUM(clicks) FILTER (WHERE click_date >=
                     (NOW() AT TIME ZONE 'Asia/Manila')::date - 6)::BIGINT AS click_7d,
                   SUM(clicks) FILTER (WHERE click_date >=
                     (NOW() AT TIME ZONE 'Asia/Manila')::date - 29)::BIGINT AS click_30d
                 FROM resource_click_daily
                 WHERE click_date >= (NOW() AT TIME ZONE 'Asia/Manila')::date - 29
                 GROUP BY directory_id
               ),
               ratings AS (
                 SELECT directory_id,AVG(rating)::NUMERIC AS rating_avg,
                        COUNT(*)::BIGINT AS rating_count
                 FROM resource_feedback GROUP BY directory_id
               )
               SELECT s.directory_id,
                 COALESCE(c.click_7d,0)::BIGINT AS click_7d,
                 COALESCE(c.click_30d,0)::BIGINT AS click_30d,
                 COALESCE(r.rating_avg,0)::NUMERIC AS rating_avg,
                 COALESCE(r.rating_count,0)::BIGINT AS rating_count
               FROM selected s
               LEFT JOIN clicks c USING(directory_id)
               LEFT JOIN ratings r USING(directory_id)""",
            (ids,),
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        directory_id = str(item["directory_id"])
        raw = (
            int(item["click_7d"] or 0) * click_7d_weight
            + int(item["click_30d"] or 0) * click_30d_weight
            + float(item["rating_avg"] or 0) * rating_avg_weight
            + min(int(item["rating_count"] or 0), 100) * rating_count_weight
            + (featured_weight if directory_id in featured else 0.0)
        )
        item["raw_score"] = max(0.0, raw)
        result.append(item)
    maximum = max((item["raw_score"] for item in result), default=0.0)
    for item in result:
        item["score"] = round(100 * item["raw_score"] / maximum) if maximum > 0 else 0
    result.sort(key=lambda item: (
        -item["score"], -int(item["click_7d"] or 0),
        -float(item["rating_avg"] or 0), item["directory_id"]
    ))
    return result


def update_recommendation_weights(actor_user_id: int, weights: dict[str, float]) -> None:
    allowed = {"click_7d", "click_30d", "rating_avg", "rating_count", "featured"}
    if set(weights) != allowed or any(not isinstance(v, (int, float)) or v < 0 or v > 1000 for v in weights.values()):
        raise ValueError("推荐权重必须包含五个指定字段，且数值范围为0–1000。")
    with connect() as conn:
        conn.execute(
            """INSERT INTO recommendation_settings(setting_key,setting_value,updated_by,updated_at)
               VALUES ('weights',%s,%s,NOW())
               ON CONFLICT(setting_key) DO UPDATE SET
                 setting_value=EXCLUDED.setting_value,
                 updated_by=EXCLUDED.updated_by,updated_at=NOW()""",
            (Jsonb(weights), actor_user_id),
        )
        conn.execute(
            """INSERT INTO audit_logs(actor_user_id,action,target_type,target_id,details)
               VALUES (%s,'update_recommendation_weights','settings','weights',%s)""",
            (actor_user_id, Jsonb(weights)),
        )

def get_recommendation_weights() -> dict[str, float]:
    defaults = {"click_7d": 1.0, "click_30d": 0.25, "rating_avg": 2.0,
                "rating_count": 0.5, "featured": 10.0}
    with connect() as conn:
        row = conn.execute(
            "SELECT setting_value FROM recommendation_settings WHERE setting_key='weights'"
        ).fetchone()
    if row and isinstance(row["setting_value"], dict):
        defaults.update({key: float(value) for key, value in row["setting_value"].items()
                         if key in defaults})
    return defaults

def request_resource_changes(resource_id: int, reviewer_id: int, note: str) -> dict[str, Any] | None:
    """Keep a submission pending while recording a change request for its owner."""
    clean_note = str(note).strip()[:500]
    if not clean_note:
        raise ValueError("请填写需要修改的具体内容。")
    with connect() as conn:
        row = conn.execute(
            """UPDATE resources SET review_note=%s,reviewed_by=%s,reviewed_at=NOW(),
                      updated_at=NOW()
               WHERE id=%s AND status='pending'
               RETURNING id,created_by,name,link,status""",
            (clean_note, reviewer_id, resource_id),
        ).fetchone()
        if not row:
            return None
        conn.execute(
            """INSERT INTO resource_review_events
               (resource_id,actor_user_id,action,note)
               VALUES (%s,%s,'needs_changes',%s)""",
            (resource_id, reviewer_id, clean_note),
        )
        conn.execute(
            """INSERT INTO audit_logs(actor_user_id,action,target_type,target_id,details)
               VALUES (%s,'request_resource_changes','resource',%s,%s)""",
            (reviewer_id, str(resource_id), Jsonb({"note": clean_note})),
        )
    return dict(row)

def update_pending_resource(resource_id: int, owner_user_id: int, *, category: str,
                            name: str, link: str, description: str) -> bool:
    """Allow only the original submitter to revise their still-pending application."""
    with connect() as conn:
        category_row = conn.execute(
            """INSERT INTO categories(name,is_active) VALUES (%s,TRUE)
               ON CONFLICT(name) DO UPDATE SET is_active=TRUE RETURNING id""",
            (category,),
        ).fetchone()
        duplicate = conn.execute(
            """SELECT id FROM resources
               WHERE LOWER(BTRIM(link))=LOWER(BTRIM(%s)) AND id<>%s
                 AND status IN ('pending','approved') LIMIT 1""",
            (link, resource_id),
        ).fetchone()
        if duplicate:
            raise ValueError("这个链接已被其他待审核或已收录资源使用。")
        row = conn.execute(
            """UPDATE resources SET category_id=%s,name=%s,link=%s,description=%s,
                      review_note='',reviewed_by=NULL,reviewed_at=NULL,updated_at=NOW()
               WHERE id=%s AND created_by=%s AND status='pending'
               RETURNING id,directory_id""",
            (category_row["id"], name, link, description, resource_id, owner_user_id),
        ).fetchone()
        if not row:
            return False
        conn.execute(
            """INSERT INTO resource_review_events
               (resource_id,directory_id,actor_user_id,action,note)
               VALUES (%s,%s,%s,'edited','申请人按审核要求修改并重新提交')""",
            (row["id"], row["directory_id"], owner_user_id),
        )
        conn.execute(
            """INSERT INTO audit_logs(actor_user_id,action,target_type,target_id,details)
               VALUES (%s,'resubmit_resource','resource',%s,%s)""",
            (owner_user_id, str(resource_id),
             Jsonb({"category": category, "name": name, "link": link})),
        )
    return True




def create_group_member_verification(*, chat_id: int, member_user_id: int,
                                     username: str | None = None,
                                     first_name: str | None = None,
                                     expires_minutes: int = 10) -> dict[str, Any]:
    """Create or refresh a durable pending verification for a new member."""
    minutes = max(1, min(int(expires_minutes), 60))
    with connect() as conn:
        row = conn.execute(
            """INSERT INTO group_member_verifications
               (chat_id,member_user_id,username,first_name,status,created_at,expires_at,verified_at)
               VALUES (%s,%s,%s,%s,'pending',NOW(),NOW()+(%s * INTERVAL '1 minute'),NULL)
               ON CONFLICT (chat_id,member_user_id) DO UPDATE SET
                 username=EXCLUDED.username, first_name=EXCLUDED.first_name,
                 status='pending', created_at=NOW(),
                 expires_at=EXCLUDED.expires_at, verified_at=NULL
               RETURNING chat_id,member_user_id,status,expires_at""",
            (int(chat_id), int(member_user_id), username, first_name, minutes),
        ).fetchone()
    return dict(row)


def get_group_member_verification(chat_id: int, member_user_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            """SELECT chat_id,member_user_id,status,expires_at
               FROM group_member_verifications
               WHERE chat_id=%s AND member_user_id=%s""",
            (int(chat_id), int(member_user_id)),
        ).fetchone()
    return dict(row) if row else None


def complete_group_member_verification(chat_id: int, member_user_id: int) -> bool:
    with connect() as conn:
        row = conn.execute(
            """UPDATE group_member_verifications SET status='verified',verified_at=NOW()
               WHERE chat_id=%s AND member_user_id=%s AND status='pending'
                 AND expires_at > NOW()
               RETURNING member_user_id""",
            (int(chat_id), int(member_user_id)),
        ).fetchone()
    return bool(row)


def reopen_group_member_verification(chat_id: int, member_user_id: int) -> None:
    """Return a claimed verification to pending if Telegram permission restore failed."""
    with connect() as conn:
        conn.execute(
            """UPDATE group_member_verifications SET status='pending',verified_at=NULL
               WHERE chat_id=%s AND member_user_id=%s AND status IN ('verified','expired')""",
            (int(chat_id), int(member_user_id)),
        )


def cancel_group_member_verification(chat_id: int, member_user_id: int) -> None:
    with connect() as conn:
        conn.execute(
            """UPDATE group_member_verifications SET status='cancelled'
               WHERE chat_id=%s AND member_user_id=%s AND status='pending'""",
            (int(chat_id), int(member_user_id)),
        )


def list_expired_group_member_verifications() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT chat_id,member_user_id FROM group_member_verifications
               WHERE status='pending' AND expires_at <= NOW()
               ORDER BY expires_at ASC LIMIT 100"""
        ).fetchall()
    return [dict(row) for row in rows]


def expire_group_member_verification(chat_id: int, member_user_id: int) -> bool:
    """Atomically claim an expired pending row so verification and timeout cannot race."""
    with connect() as conn:
        row = conn.execute(
            """UPDATE group_member_verifications SET status='expired'
               WHERE chat_id=%s AND member_user_id=%s AND status='pending'
                 AND expires_at <= NOW()
               RETURNING member_user_id""",
            (int(chat_id), int(member_user_id)),
        ).fetchone()
    return bool(row)
