-- Thane Public Toilet Locator: SQLite fallback schema (SQLite 3.24+ with R*Tree, built into Python)
-- Geospatial index = R*Tree bounding-box table; exact Haversine distance is computed
-- by a SQL function (haversine_m) that the app registers on each connection.
-- Rating / fee consensus are computed in app/rating.py using the same formulas as
-- the PostGIS functions in schema_postgis.sql.

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS toilets (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    source_key       TEXT UNIQUE NOT NULL,
    source           TEXT NOT NULL CHECK (source IN ('osm','manual','smart_city','opencity','merged','demo','user')),
    osm_id          TEXT,
    name             TEXT,
    lat              REAL NOT NULL CHECK (lat BETWEEN -90 AND 90),
    lng              REAL NOT NULL CHECK (lng BETWEEN -180 AND 180),
    coord_status     TEXT NOT NULL DEFAULT 'osm' CHECK (coord_status IN ('osm','official','surveyed','placeholder')),
    ward             TEXT,
    locality         TEXT,
    facility_type    TEXT,
    fee_status       TEXT NOT NULL DEFAULT 'unknown' CHECK (fee_status IN ('free','paid','unknown')),
    fee_amount_inr   REAL,
    charge           TEXT,
    access           TEXT DEFAULT 'unknown',
    wheelchair       TEXT DEFAULT 'unknown' CHECK (wheelchair IN ('yes','limited','no','unknown')),
    female           INTEGER,
    male             INTEGER,
    unisex           INTEGER,
    is_pink          INTEGER NOT NULL DEFAULT 0,
    changing_table   INTEGER,
    drinking_water   INTEGER,
    shower           INTEGER,
    opening_hours    TEXT,
    is_24x7          INTEGER NOT NULL DEFAULT 0,
    operator         TEXT,
    verified_by      TEXT,
    verified_on      TEXT,
    source_ref       TEXT,
    details          TEXT,
    is_active        INTEGER NOT NULL DEFAULT 1,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    updated_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

-- Spatial index (points stored as zero-area boxes)
CREATE VIRTUAL TABLE IF NOT EXISTS toilets_rtree USING rtree(id, min_lat, max_lat, min_lng, max_lng);

CREATE TRIGGER IF NOT EXISTS toilets_rtree_ins AFTER INSERT ON toilets BEGIN
    INSERT INTO toilets_rtree VALUES (new.id, new.lat, new.lat, new.lng, new.lng);
END;
CREATE TRIGGER IF NOT EXISTS toilets_rtree_upd AFTER UPDATE OF lat, lng ON toilets BEGIN
    UPDATE toilets_rtree SET min_lat = new.lat, max_lat = new.lat, min_lng = new.lng, max_lng = new.lng
    WHERE id = new.id;
END;
CREATE TRIGGER IF NOT EXISTS toilets_rtree_del AFTER DELETE ON toilets BEGIN
    DELETE FROM toilets_rtree WHERE id = old.id;
END;

CREATE TABLE IF NOT EXISTS toilet_reviews (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    toilet_id         INTEGER NOT NULL REFERENCES toilets(id) ON DELETE CASCADE,
    rating            INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    comment           TEXT CHECK (comment IS NULL OR length(comment) <= 280),
    reporter_hash     TEXT NOT NULL,
    near_toilet       INTEGER NOT NULL DEFAULT 0,
    is_hidden         INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS toilet_reviews_toilet_idx ON toilet_reviews (toilet_id, created_at);
CREATE INDEX IF NOT EXISTS toilet_reviews_reporter_idx ON toilet_reviews (reporter_hash, toilet_id, created_at);

CREATE TABLE IF NOT EXISTS fee_reports (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    toilet_id         INTEGER NOT NULL REFERENCES toilets(id) ON DELETE CASCADE,
    is_free           INTEGER NOT NULL,
    fee_amount_inr    REAL CHECK (fee_amount_inr IS NULL OR (fee_amount_inr >= 0 AND fee_amount_inr <= 100)),
    reporter_hash     TEXT NOT NULL,
    near_toilet       INTEGER NOT NULL DEFAULT 0,
    is_hidden         INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS fee_reports_toilet_idx ON fee_reports (toilet_id, created_at);
CREATE INDEX IF NOT EXISTS fee_reports_reporter_idx ON fee_reports (reporter_hash, toilet_id, created_at);

CREATE TABLE IF NOT EXISTS seed_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
