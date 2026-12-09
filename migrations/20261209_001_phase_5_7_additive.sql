-- Additive migration only. Run against a disposable TEST database first.
-- Never run this file against production until backup/restore and staging validation pass.
BEGIN;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE resources
    ADD COLUMN IF NOT EXISTS is_featured BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE resources
    ADD COLUMN IF NOT EXISTS featured_rank INTEGER NOT NULL DEFAULT 0;
ALTER TABLE resources
    ADD COLUMN IF NOT EXISTS submitted_source TEXT NOT NULL DEFAULT 'legacy';
ALTER TABLE resources
    ADD COLUMN IF NOT EXISTS link_last_checked_at TIMESTAMPTZ;
ALTER TABLE resources
    ADD COLUMN IF NOT EXISTS link_health TEXT NOT NULL DEFAULT 'unknown';

-- Original data.json IDs are kept in directory_id; do not rewrite resource PKs.
CREATE UNIQUE INDEX IF NOT EXISTS uq_resources_directory_id
    ON resources(directory_id) WHERE directory_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_resources_featured
    ON resources(is_featured DESC, featured_rank DESC, updated_at DESC)
    WHERE status = 'approved';

CREATE TABLE IF NOT EXISTS resource_review_events (
    id BIGSERIAL PRIMARY KEY,
    resource_id BIGINT NOT NULL REFERENCES resources(id) ON DELETE RESTRICT,
    directory_id BIGINT,
    actor_user_id BIGINT NOT NULL,
    action TEXT NOT NULL CHECK (action IN
        ('submitted','approved','rejected','needs_changes','disabled','restored','edited')),
    note TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_resource_review_events_resource
    ON resource_review_events(resource_id, created_at DESC);

CREATE TABLE IF NOT EXISTS resource_link_checks (
    id BIGSERIAL PRIMARY KEY,
    resource_id BIGINT REFERENCES resources(id) ON DELETE RESTRICT,
    directory_id BIGINT,
    checked_url TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('reachable','unreachable','unknown','blocked','error')),
    http_status INTEGER,
    error_summary TEXT NOT NULL DEFAULT '',
    checked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_resource_link_checks_resource
    ON resource_link_checks(directory_id, checked_at DESC);

CREATE TABLE IF NOT EXISTS merchant_profiles (
    id BIGSERIAL PRIMARY KEY,
    telegram_user_id BIGINT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    contact_username TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS promotion_events (
    id BIGSERIAL PRIMARY KEY,
    order_id BIGINT NOT NULL REFERENCES orders(id) ON DELETE RESTRICT,
    advertisement_id BIGINT REFERENCES advertisements(id) ON DELETE RESTRICT,
    event_type TEXT NOT NULL CHECK (event_type IN ('impression','click')),
    telegram_user_id BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_promotion_events_order_time
    ON promotion_events(order_id, created_at DESC);

CREATE TABLE IF NOT EXISTS recommendation_settings (
    setting_key TEXT PRIMARY KEY,
    setting_value JSONB NOT NULL,
    updated_by BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO recommendation_settings(setting_key, setting_value)
VALUES
    ('weights', '{"click_7d": 1.0, "click_30d": 0.25, "rating_avg": 2.0, "rating_count": 0.5, "featured": 10.0}'::jsonb),
    ('minimum_rating_count', '1'::jsonb),
    ('enabled', 'true'::jsonb)
ON CONFLICT (setting_key) DO NOTHING;

INSERT INTO schema_migrations(version)
VALUES ('20261209_001_phase_5_7_additive')
ON CONFLICT (version) DO NOTHING;

COMMIT;
