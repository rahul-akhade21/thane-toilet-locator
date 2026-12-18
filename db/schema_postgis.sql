-- Thane Public Toilet Locator: PostgreSQL 14+ / PostGIS 3 schema
-- Apply with:  psql "$DATABASE_URL" -f db/schema_postgis.sql
-- Idempotent: safe to re-run.

CREATE EXTENSION IF NOT EXISTS postgis;

-- ---------------------------------------------------------------------------
-- toilets: one row per physical facility (after proximity de-duplication)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS toilets (
    id               BIGSERIAL PRIMARY KEY,
    source_key       TEXT UNIQUE NOT NULL,          -- e.g. 'osm:node/123', 'manual:TMC-W12-004', 'demo:7'
    source           TEXT NOT NULL CHECK (source IN ('osm','manual','smart_city','opencity','merged','demo','user')),
    osm_id          TEXT,                          -- ';'-joined OSM ids folded into this row
    name             TEXT,
    lat              DOUBLE PRECISION NOT NULL CHECK (lat BETWEEN -90 AND 90),
    lng              DOUBLE PRECISION NOT NULL CHECK (lng BETWEEN -180 AND 180),
    coord_status     TEXT NOT NULL DEFAULT 'osm'
                     CHECK (coord_status IN ('osm','official','surveyed','placeholder')), -- placeholder = pin NOT yet verified
    geog             GEOGRAPHY(POINT, 4326)
                     GENERATED ALWAYS AS (ST_SetSRID(ST_MakePoint(lng, lat), 4326)::geography) STORED,
    ward             TEXT,                          -- TMC prabhag samiti / ward, from manual data
    locality         TEXT,
    facility_type    TEXT,                          -- public, community, pay_and_use, she_toilet, urban_restroom, ...
    fee_status       TEXT NOT NULL DEFAULT 'unknown' CHECK (fee_status IN ('free','paid','unknown')),
    fee_amount_inr   NUMERIC(6,2),
    charge           TEXT,                          -- raw OSM charge tag, e.g. 'INR 5'
    access           TEXT DEFAULT 'unknown',        -- public, customers, permissive, private, unknown
    wheelchair       TEXT DEFAULT 'unknown' CHECK (wheelchair IN ('yes','limited','no','unknown')),
    female           BOOLEAN,
    male             BOOLEAN,
    unisex           BOOLEAN,
    is_pink          BOOLEAN NOT NULL DEFAULT FALSE, -- women-only "pink"/"she" toilet
    changing_table   BOOLEAN,
    drinking_water   BOOLEAN,
    shower           BOOLEAN,
    opening_hours    TEXT,                          -- raw OSM opening_hours syntax
    is_24x7          BOOLEAN NOT NULL DEFAULT FALSE,
    operator         TEXT,
    verified_by      TEXT,                          -- who manually verified (manual rows)
    verified_on      DATE,
    source_ref       TEXT,                          -- URL / document reference for manual rows
    details          TEXT,                          -- short public note, e.g. seat counts
    is_active        BOOLEAN NOT NULL DEFAULT TRUE,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Geospatial index: GiST on geography powers ST_DWithin and KNN (<->) ordering.
CREATE INDEX IF NOT EXISTS toilets_geog_gix ON toilets USING GIST (geog);
CREATE INDEX IF NOT EXISTS toilets_active_idx ON toilets (is_active);

-- ---------------------------------------------------------------------------
-- toilet_reviews: cleanliness ratings (1-5)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS toilet_reviews (
    id                BIGSERIAL PRIMARY KEY,
    toilet_id         BIGINT NOT NULL REFERENCES toilets(id) ON DELETE CASCADE,
    rating            SMALLINT NOT NULL CHECK (rating BETWEEN 1 AND 5),
    comment           TEXT CHECK (char_length(comment) <= 280),
    reporter_hash     TEXT NOT NULL,               -- salted hash of IP+UA; never store raw IP
    near_toilet       BOOLEAN NOT NULL DEFAULT FALSE, -- reporter's GPS was within NEAR_TOILET_M
    is_hidden         BOOLEAN NOT NULL DEFAULT FALSE, -- moderation switch
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS toilet_reviews_toilet_idx ON toilet_reviews (toilet_id, created_at DESC);
CREATE INDEX IF NOT EXISTS toilet_reviews_reporter_idx ON toilet_reviews (reporter_hash, toilet_id, created_at DESC);

-- ---------------------------------------------------------------------------
-- fee_reports: crowd reports of free vs paid (+ amount)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS fee_reports (
    id                BIGSERIAL PRIMARY KEY,
    toilet_id         BIGINT NOT NULL REFERENCES toilets(id) ON DELETE CASCADE,
    is_free           BOOLEAN NOT NULL,
    fee_amount_inr    NUMERIC(6,2) CHECK (fee_amount_inr IS NULL OR (fee_amount_inr >= 0 AND fee_amount_inr <= 100)),
    reporter_hash     TEXT NOT NULL,
    near_toilet       BOOLEAN NOT NULL DEFAULT FALSE,
    is_hidden         BOOLEAN NOT NULL DEFAULT FALSE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS fee_reports_toilet_idx ON fee_reports (toilet_id, created_at DESC);

-- ---------------------------------------------------------------------------
-- Rating engine
--   Each review's weight  w = 0.5 ^ (age_days / half_life)   (x0.5 if not near toilet)
--   Score = (C*m + SUM(w*rating)) / (C + SUM(w))              (Bayesian damping)
--   m = prior mean (3.0), C = prior weight (2 pseudo-reviews)
-- A single 5-star review gives (2*3 + 5)/3 = 3.67, not 5.0; a year-old review
-- carries ~6% of a fresh one's weight, so recent visits dominate.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION toilet_cleanliness(
    p_toilet_id   BIGINT,
    p_prior_mean  DOUBLE PRECISION DEFAULT 3.0,
    p_prior_wt    DOUBLE PRECISION DEFAULT 2.0,
    p_half_life   DOUBLE PRECISION DEFAULT 90
) RETURNS TABLE (score NUMERIC, review_count INT, effective_weight NUMERIC, last_review_at TIMESTAMPTZ)
LANGUAGE sql STABLE AS $$
    WITH w AS (
        SELECT rating,
               created_at,
               power(0.5, EXTRACT(EPOCH FROM (now() - created_at)) / 86400.0 / p_half_life)
                 * CASE WHEN near_toilet THEN 1.0 ELSE 0.5 END AS wt
        FROM toilet_reviews
        WHERE toilet_id = p_toilet_id AND NOT is_hidden
    )
    SELECT CASE WHEN count(*) = 0 THEN NULL
                ELSE round(((p_prior_wt * p_prior_mean + sum(wt * rating)) / (p_prior_wt + sum(wt)))::numeric, 1)
           END,
           count(*)::int,
           round(coalesce(sum(wt), 0)::numeric, 2),
           max(created_at)
    FROM w;
$$;

-- Fee consensus: recency-weighted vote of crowd reports, seeded by the
-- catalogue value (OSM/manual) as one vote (two if manually verified).
DROP FUNCTION IF EXISTS toilet_fee_consensus(BIGINT, DOUBLE PRECISION, DOUBLE PRECISION);
CREATE OR REPLACE FUNCTION toilet_fee_consensus(
    p_toilet_id  BIGINT,
    p_half_life  DOUBLE PRECISION DEFAULT 60,
    p_threshold  DOUBLE PRECISION DEFAULT 0.65
) RETURNS TABLE (status TEXT, fee_amount_inr NUMERIC, free_share NUMERIC, report_count INT,
                  last_report_at TIMESTAMPTZ)
LANGUAGE sql STABLE AS $$
    WITH base AS (
        SELECT CASE fee_status WHEN 'free' THEN 1.0 WHEN 'paid' THEN 0.0 END AS free_vote,
               CASE WHEN verified_on IS NOT NULL THEN 2.0 ELSE 1.0 END AS wt,
               fee_amount_inr AS amt
        FROM toilets WHERE id = p_toilet_id AND fee_status <> 'unknown'
    ), crowd AS (
        SELECT CASE WHEN is_free THEN 1.0 ELSE 0.0 END AS free_vote,
               power(0.5, EXTRACT(EPOCH FROM (now() - created_at)) / 86400.0 / p_half_life)
                 * CASE WHEN near_toilet THEN 1.0 ELSE 0.5 END AS wt,
               fee_amount_inr AS amt
        FROM fee_reports WHERE toilet_id = p_toilet_id AND NOT is_hidden
    ), votes AS (SELECT * FROM base UNION ALL SELECT * FROM crowd),
    agg AS (
        SELECT sum(free_vote * wt) / nullif(sum(wt), 0) AS share FROM votes
    )
    SELECT CASE WHEN agg.share IS NULL THEN 'unknown'
                WHEN agg.share >= p_threshold THEN 'free'
                WHEN agg.share <= 1 - p_threshold THEN 'paid'
                ELSE 'disputed' END,
           -- most recent paid amount (crowd first, then catalogue)
           (SELECT fee_amount_inr FROM fee_reports
             WHERE toilet_id = p_toilet_id AND NOT is_free AND NOT is_hidden AND fee_amount_inr IS NOT NULL
             ORDER BY created_at DESC LIMIT 1),
           round(agg.share::numeric, 2),
           (SELECT count(*)::int FROM fee_reports WHERE toilet_id = p_toilet_id AND NOT is_hidden),
           (SELECT max(created_at) FROM fee_reports WHERE toilet_id = p_toilet_id AND NOT is_hidden)
    FROM agg;
$$;

-- ---------------------------------------------------------------------------
-- nearby_toilets(lat, lng, radius_meters, limit)
--   ST_DWithin uses the GiST index for the radius filter;
--   ORDER BY geog <-> point uses the index for KNN ordering.
-- ---------------------------------------------------------------------------
DROP FUNCTION IF EXISTS nearby_toilets(DOUBLE PRECISION, DOUBLE PRECISION, DOUBLE PRECISION, INT);
CREATE OR REPLACE FUNCTION nearby_toilets(
    p_lat DOUBLE PRECISION,
    p_lng DOUBLE PRECISION,
    p_radius_m DOUBLE PRECISION DEFAULT 2000,
    p_limit INT DEFAULT 50
) RETURNS TABLE (
    id BIGINT, name TEXT, lat DOUBLE PRECISION, lng DOUBLE PRECISION,
    distance_m DOUBLE PRECISION, distance_km NUMERIC,
    facility_type TEXT, locality TEXT, ward TEXT, source TEXT,
    wheelchair TEXT, female BOOLEAN, male BOOLEAN, unisex BOOLEAN, is_pink BOOLEAN,
    changing_table BOOLEAN, drinking_water BOOLEAN, shower BOOLEAN,
    is_24x7 BOOLEAN, opening_hours TEXT, access TEXT, coord_status TEXT,
    cleanliness NUMERIC, review_count INT,
    fee_status TEXT, fee_amount_inr NUMERIC
)
LANGUAGE sql STABLE AS $$
    WITH me AS (SELECT ST_SetSRID(ST_MakePoint(p_lng, p_lat), 4326)::geography AS g),
    cand AS (
        SELECT t.*, ST_Distance(t.geog, me.g) AS d
        FROM toilets t, me
        WHERE t.is_active
          AND t.access NOT IN ('private', 'no')
          AND ST_DWithin(t.geog, me.g, p_radius_m)
        ORDER BY t.geog <-> me.g
        LIMIT p_limit
    )
    SELECT c.id, c.name, c.lat, c.lng,
           round(c.d::numeric, 0)::double precision, round((c.d / 1000.0)::numeric, 2),
           c.facility_type, c.locality, c.ward, c.source,
           c.wheelchair, c.female, c.male, c.unisex, c.is_pink,
           c.changing_table, c.drinking_water, c.shower,
           c.is_24x7, c.opening_hours, c.access, c.coord_status,
           r.score, r.review_count,
           f.status, coalesce(f.fee_amount_inr, c.fee_amount_inr)
    FROM cand c
    CROSS JOIN LATERAL toilet_cleanliness(c.id) r
    CROSS JOIN LATERAL toilet_fee_consensus(c.id) f
    ORDER BY c.d;
$$;

-- Example:
--   SELECT * FROM nearby_toilets(19.1862, 72.9759, 1500, 20);   -- around Thane station (W)

-- ---------------------------------------------------------------------------
-- Migrations for databases created by an earlier version (safe to re-run)
-- ---------------------------------------------------------------------------
ALTER TABLE toilets ADD COLUMN IF NOT EXISTS details TEXT;
ALTER TABLE toilets DROP CONSTRAINT IF EXISTS toilets_source_check;
ALTER TABLE toilets ADD CONSTRAINT toilets_source_check
    CHECK (source IN ('osm','manual','smart_city','opencity','merged','demo','user'));
ALTER TABLE toilets DROP CONSTRAINT IF EXISTS toilets_coord_status_check;
ALTER TABLE toilets ADD CONSTRAINT toilets_coord_status_check
    CHECK (coord_status IN ('osm','official','surveyed','placeholder'));

-- Remembers which seed file was last loaded, so restarts skip an unchanged seed.
CREATE TABLE IF NOT EXISTS seed_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
