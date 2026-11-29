-- Data foundation for the guided advisor and data enrichment (docs/systems/enrichment.md, advisor.md).
-- Generic across domains ('ev' first, 'shopping' next): one fact store, one profile, one demand counter.

-- A catalogue fact with its proof. The current value of (domain, entity, field) is the newest VERIFIED,
-- UNEXPIRED fact, preferring the more trusted source kind (agency_platform.catalog.facts.current).
CREATE TABLE IF NOT EXISTS catalog_facts (
    id            BIGINT        NOT NULL AUTO_INCREMENT,
    domain        VARCHAR(32)   NOT NULL,                 -- 'ev'
    entity        VARCHAR(190)  NOT NULL,                 -- e.g. 'kia|ev3' (normalised make|model)
    field         VARCHAR(64)   NOT NULL,                 -- 'body_type', 'price_fr', 'factory_country' …
    value         JSON          NOT NULL,                 -- typed by the field spec
    unit          VARCHAR(16)   NULL,                     -- 'EUR', 'seats' …
    source_kind   VARCHAR(16)   NOT NULL,                 -- official | open_data | maker | web
    source_name   VARCHAR(120)  NOT NULL,                 -- 'Wikidata', 'renault.fr' …
    source_url    VARCHAR(500)  NOT NULL,
    quote         VARCHAR(1000) NOT NULL DEFAULT '',      -- the exact text the value came from
    retrieved_at  DATETIME(6)   NOT NULL,
    valid_until   DATETIME(6)   NOT NULL,
    status        VARCHAR(16)   NOT NULL,                 -- verified | needs_review | rejected
    reviewed_by   VARCHAR(255)  NULL,
    reviewed_at   DATETIME(6)   NULL,
    created_at    DATETIME(6)   NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_catalog_facts_source (domain, entity, field, source_url(255)),
    KEY idx_catalog_facts_lookup (domain, entity, field, status),
    KEY idx_catalog_facts_review (status, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- What still needs looking up. One row per (domain, entity, field); asking again re-queues a finished row.
CREATE TABLE IF NOT EXISTS enrichment_queue (
    id            BIGINT        NOT NULL AUTO_INCREMENT,
    domain        VARCHAR(32)   NOT NULL,
    entity        VARCHAR(190)  NOT NULL,
    field         VARCHAR(64)   NOT NULL,
    reason        VARCHAR(16)   NOT NULL,                 -- nightly | user_need | expired | manual
    priority      INT           NOT NULL DEFAULT 0,       -- higher first (user_need > nightly)
    status        VARCHAR(16)   NOT NULL DEFAULT 'queued', -- queued | running | done | failed
    attempts      INT           NOT NULL DEFAULT 0,
    claim_token   CHAR(32)      NULL,
    claimed_at    DATETIME(6)   NULL,
    last_error    VARCHAR(500)  NULL,
    requested_at  DATETIME(6)   NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    finished_at   DATETIME(6)   NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_enrichment_queue_item (domain, entity, field),
    KEY idx_enrichment_queue_next (status, priority, requested_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- The "About you" profile: one row per user × domain × key. Visible and deletable in Account.
CREATE TABLE IF NOT EXISTS user_preferences (
    user_id     CHAR(36)     NOT NULL,
    domain      VARCHAR(32)  NOT NULL,                    -- 'ev', 'shopping', 'general'
    pref_key    VARCHAR(64)  NOT NULL,                    -- 'km_per_year', 'home_charging', 'budget' …
    value       JSON         NOT NULL,                    -- a number, a choice, or {"min":…, "max":…}
    source      VARCHAR(16)  NOT NULL,                    -- form | chat | account | default
    updated_at  DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (user_id, domain, pref_key),
    CONSTRAINT fk_user_preferences_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE  -- erased with the account
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- What people look for, as anonymous weekly counts (no user id).
CREATE TABLE IF NOT EXISTS demand_stats (
    week      DATE          NOT NULL,                     -- Monday of the ISO week (UTC)
    domain    VARCHAR(32)   NOT NULL,
    category  VARCHAR(200)  NOT NULL,                     -- 'ev · budget <30k · FR · SUV · Europe'
    count     INT           NOT NULL DEFAULT 0,
    PRIMARY KEY (week, domain, category)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
