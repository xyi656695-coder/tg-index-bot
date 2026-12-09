-- Test-only bootstrap schema for tg-index-bot.
-- Derived from database.py SCHEMA_SQL.
-- Creates structure only: no production connection, no UPDATE/DELETE, no real data.
-- Run ONLY against the isolated Neon TEST_DATABASE_URL.
BEGIN;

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

COMMIT;
