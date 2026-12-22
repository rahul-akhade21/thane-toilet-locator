"""Storage backends: SQLite (R*Tree + Haversine) and PostgreSQL/PostGIS.

Both expose the same small interface used by app/main.py. Pick one with
DATABASE_URL (sqlite:///path.db or postgresql://...).
"""
from __future__ import annotations

import hashlib
import logging
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Sequence

from .config import ROOT, settings
from .coverage import IS_THANE_SQL, city_of
from .geo import bbox_around, haversine_m
from .rating import cleanliness, fee_consensus

log = logging.getLogger("uvicorn.error")  # shows up in the server log

CANDIDATE_CAP = 300  # max rows pulled from the radius query (after the SQL filters below)
NO_CAP = 1_000_000   # for filters that are finished in Python, so no match is cut off

# Filters applied inside the radius query, before the cap. Otherwise a rare feature
# (wheelchair access, say) would only be looked for among the nearest 300 toilets.
# The fragments are constants (never user input) and valid in SQLite and PostgreSQL.
SQL_FILTERS = {
    "access_public": "t.access IN ('public', 'permissive')",
    "access_customers": "t.access = 'customers'",
    "gender_women": "(t.is_pink IS TRUE OR t.female IS TRUE OR t.unisex IS TRUE)",
    "gender_men": "(t.male IS TRUE OR t.unisex IS TRUE)",
    "gender_unisex": "t.unisex IS TRUE",
    "city_Thane": IS_THANE_SQL,
    "city_Mumbai": f"NOT {IS_THANE_SQL}",
    "wheelchair": "t.wheelchair IN ('yes', 'limited')",
    "changing_table": "t.changing_table IS TRUE",
    "drinking_water": "t.drinking_water IS TRUE",
    "shower": "t.shower IS TRUE",
    # Pre-filters: these drop rows that can't match; app/main.py makes the final decision.
    "has_hours": "t.opening_hours IS NOT NULL",
    "has_fee_info": "(t.fee_status <> 'unknown' OR EXISTS (SELECT 1 FROM fee_reports f WHERE f.toilet_id = t.id))",
    "has_reviews": "EXISTS (SELECT 1 FROM toilet_reviews v WHERE v.toilet_id = t.id)",
}
VISIBLE = "t.is_active {active} AND coalesce(t.access, '') NOT IN ('private', 'no')"


def _where(filters: Sequence[str]) -> str:
    return "".join(f" AND {SQL_FILTERS[f]}" for f in filters)

TOILET_COLS = (
    "id, source, osm_id, name, lat, lng, coord_status, ward, locality, facility_type, fee_status, "
    "fee_amount_inr, charge, access, wheelchair, female, male, unisex, is_pink, changing_table, "
    "drinking_water, shower, opening_hours, is_24x7, operator, verified_on, source_ref, details"
)


TOILET_COLS_T = ", ".join("t." + c.strip() for c in TOILET_COLS.split(","))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _bool(v):
    return None if v is None else bool(v)


class Repo:
    """Interface. All methods return plain dicts."""

    def nearby(self, lat: float, lng: float, radius_m: float, filters: Sequence[str] = (),
               cap: int = CANDIDATE_CAP) -> list[dict]: ...
    def count_nearby(self, lat: float, lng: float, radius_m: float) -> int: ...
    def get(self, toilet_id: int) -> Optional[dict]: ...
    def recent_reviews(self, toilet_id: int, limit: int = 5) -> list[dict]: ...
    def has_recent_review(self, reporter: str, toilet_id: int, since: datetime) -> bool: ...
    def has_recent_fee_report(self, reporter: str, toilet_id: int, since: datetime) -> bool: ...
    def add_submission(self, toilet_id: int, reporter: str, near: bool, rating: Optional[int],
                       comment: Optional[str], is_free: Optional[bool], fee: Optional[float]) -> None: ...
    def summary(self) -> dict: ...


def _shape(row: dict, clean, fee, distance_m: Optional[float] = None) -> dict:
    out = {
        "id": row["id"],
        "name": row["name"] or "Public toilet",
        "lat": row["lat"],
        "lng": row["lng"],
        "coord_status": row["coord_status"],
        "osm_id": row["osm_id"],
        "facility_type": row["facility_type"],
        "locality": row["locality"],
        "ward": row["ward"],
        "source": row["source"],
        "access": row["access"],
        "wheelchair": row["wheelchair"],
        "female": _bool(row["female"]),
        "male": _bool(row["male"]),
        "unisex": _bool(row["unisex"]),
        "is_pink": bool(row["is_pink"]),
        "changing_table": _bool(row["changing_table"]),
        "drinking_water": _bool(row["drinking_water"]),
        "shower": _bool(row["shower"]),
        "opening_hours": row["opening_hours"],
        "is_24x7": bool(row["is_24x7"]),
        "operator": row["operator"],
        "source_ref": row["source_ref"],
        "details": row["details"],
        "verified": row["verified_on"] is not None,
        "cleanliness": {"score": clean.score, "review_count": clean.review_count,
                        "last_review_at": clean.last_review_at},
        "fee": {"status": fee.status, "amount_inr": fee.fee_amount_inr,
                "free_share": fee.free_share, "report_count": fee.report_count,
                "last_report_at": fee.last_report_at},
        "city": city_of(row["lat"], row["lng"], row["source"]),
    }
    if distance_m is not None:
        out["distance_m"] = round(distance_m)
    return out


# ---------------------------------------------------------------------------
# SQLite
# ---------------------------------------------------------------------------
class SQLiteRepo(Repo):
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        with self._conn() as c:
            c.executescript((ROOT / "db" / "schema_sqlite.sql").read_text())
            cols = {r[1] for r in c.execute("PRAGMA table_info(toilets)")}
            if "details" not in cols:  # database from an earlier version
                c.execute("ALTER TABLE toilets ADD COLUMN details TEXT")

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.create_function("haversine_m", 4, haversine_m, deterministic=True)
            self._local.conn = conn
        return conn

    def _reviews_for(self, ids: list[int]) -> dict[int, list[dict]]:
        out: dict[int, list[dict]] = {i: [] for i in ids}
        if not ids:
            return out
        q = ",".join("?" * len(ids))
        for r in self._conn().execute(
            f"SELECT toilet_id, rating, near_toilet, created_at FROM toilet_reviews "
            f"WHERE is_hidden = 0 AND toilet_id IN ({q})", ids):
            out[r["toilet_id"]].append(dict(r))
        return out

    def _fees_for(self, ids: list[int]) -> dict[int, list[dict]]:
        out: dict[int, list[dict]] = {i: [] for i in ids}
        if not ids:
            return out
        q = ",".join("?" * len(ids))
        for r in self._conn().execute(
            f"SELECT toilet_id, is_free, fee_amount_inr, near_toilet, created_at FROM fee_reports "
            f"WHERE is_hidden = 0 AND toilet_id IN ({q})", ids):
            out[r["toilet_id"]].append(dict(r))
        return out

    def _enrich(self, rows: list[dict], dists: Optional[dict[int, float]] = None) -> list[dict]:
        ids = [r["id"] for r in rows]
        revs, fees = self._reviews_for(ids), self._fees_for(ids)
        out = []
        for r in rows:
            c = cleanliness(revs[r["id"]])
            f = fee_consensus(r["fee_status"], r["fee_amount_inr"], r["verified_on"] is not None, fees[r["id"]])
            out.append(_shape(r, c, f, dists.get(r["id"]) if dists else None))
        return out

    # R*Tree prunes to the bounding box; haversine_m() gives exact metres. The index stores
    # 32-bit floats rounded outwards, so test for overlap rather than containment: otherwise
    # a toilet right at the edge of a small box is missed.
    _IN_BOX = ("r.max_lat >= ? AND r.min_lat <= ? AND r.max_lng >= ? AND r.min_lng <= ? AND "
               + VISIBLE.format(active="= 1"))

    def count_nearby(self, lat, lng, radius_m):
        return self._conn().execute(
            f"SELECT count(*) FROM toilets_rtree r JOIN toilets t ON t.id = r.id "
            f"WHERE {self._IN_BOX} AND haversine_m(?, ?, t.lat, t.lng) <= ?",
            (*bbox_around(lat, lng, radius_m), lat, lng, radius_m)).fetchone()[0]

    def nearby(self, lat, lng, radius_m, filters=(), cap=CANDIDATE_CAP):
        rows = self._conn().execute(
            f"""
            SELECT * FROM (
              SELECT {TOILET_COLS_T},
                     haversine_m(?, ?, t.lat, t.lng) AS distance_m
              FROM toilets_rtree r JOIN toilets t ON t.id = r.id
              WHERE {self._IN_BOX}{_where(filters)}
            ) WHERE distance_m <= ?
            ORDER BY distance_m LIMIT ?
            """,
            (lat, lng, *bbox_around(lat, lng, radius_m), radius_m, cap),
        ).fetchall()
        rows = [dict(r) for r in rows]
        return self._enrich(rows, {r["id"]: r["distance_m"] for r in rows})

    def get(self, toilet_id):
        row = self._conn().execute(f"SELECT {TOILET_COLS} FROM toilets WHERE id = ? AND is_active = 1",
                                   (toilet_id,)).fetchone()
        return self._enrich([dict(row)])[0] if row else None

    def recent_reviews(self, toilet_id, limit=5):
        return [dict(r) for r in self._conn().execute(
            "SELECT rating, comment, created_at FROM toilet_reviews WHERE toilet_id = ? AND is_hidden = 0 "
            "ORDER BY created_at DESC LIMIT ?", (toilet_id, limit))]

    def has_recent_review(self, reporter, toilet_id, since):
        return self._conn().execute(
            "SELECT 1 FROM toilet_reviews WHERE reporter_hash = ? AND toilet_id = ? AND created_at >= ? LIMIT 1",
            (reporter, toilet_id, _iso(since))).fetchone() is not None

    def has_recent_fee_report(self, reporter, toilet_id, since):
        return self._conn().execute(
            "SELECT 1 FROM fee_reports WHERE reporter_hash = ? AND toilet_id = ? AND created_at >= ? LIMIT 1",
            (reporter, toilet_id, _iso(since))).fetchone() is not None

    def add_submission(self, toilet_id, reporter, near, rating, comment, is_free, fee):
        conn = self._conn()
        with conn:  # one transaction
            if rating is not None:
                conn.execute("INSERT INTO toilet_reviews (toilet_id, rating, comment, reporter_hash, near_toilet) "
                             "VALUES (?, ?, ?, ?, ?)", (toilet_id, rating, comment, reporter, int(near)))
            if is_free is not None:
                conn.execute("INSERT INTO fee_reports (toilet_id, is_free, fee_amount_inr, reporter_hash, near_toilet) "
                             "VALUES (?, ?, ?, ?, ?)", (toilet_id, int(is_free), fee, reporter, int(near)))

    def meta_get(self, k):
        r = self._conn().execute("SELECT v FROM seed_meta WHERE k = ?", (k,)).fetchone()
        return r[0] if r else None

    def meta_set(self, k, v):
        with self._conn() as c:
            c.execute("INSERT INTO seed_meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (k, v))

    def summary(self):
        c = self._conn()
        return {
            "toilets": c.execute("SELECT count(*) FROM toilets WHERE is_active = 1").fetchone()[0],
            "demo_rows": c.execute("SELECT count(*) FROM toilets WHERE source = 'demo'").fetchone()[0],
            "reviews": c.execute("SELECT count(*) FROM toilet_reviews").fetchone()[0],
        }


# ---------------------------------------------------------------------------
# PostgreSQL / PostGIS
# ---------------------------------------------------------------------------
class PostgresRepo(Repo):
    LOCK_TIMEOUT_S = 5
    SCHEMA_ATTEMPTS = 3

    def __init__(self, dsn: str):
        import psycopg  # lazy: only needed for Postgres
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool
        self.dsn = dsn
        log.info("Connecting to the database")
        with psycopg.connect(dsn, autocommit=True, connect_timeout=30) as conn:
            self._apply_schema(conn)
        log.info("Database ready")
        # Reuse TLS connections: hosted Postgres (Neon/Supabase) is far from the API server.
        self.pool = ConnectionPool(dsn, min_size=1, max_size=5, open=True, check=ConnectionPool.check_connection,
                                   kwargs={"row_factory": dict_row, "autocommit": True})

    def _apply_schema(self, conn) -> None:
        """Runs schema_postgis.sql, but only when it differs from what this database has.

        The script takes exclusive locks. If any other session holds the table, it would wait
        for ever, before the server has logged a line, and block every reader behind it. So
        it gives up after a few seconds, and an existing database is then used as it is."""
        import psycopg
        sql = (ROOT / "db" / "schema_postgis.sql").read_text()
        digest = hashlib.sha256(sql.encode()).hexdigest()
        exists = conn.execute("SELECT to_regclass('toilets') IS NOT NULL AND to_regclass('seed_meta') IS NOT NULL"
                              ).fetchone()[0]
        if exists:
            row = conn.execute("SELECT v FROM seed_meta WHERE k = 'schema_sha256'").fetchone()
            if row and row[0] == digest:
                return
        for attempt in range(1, self.SCHEMA_ATTEMPTS + 1):
            try:
                with conn.transaction():
                    conn.execute(f"SET LOCAL lock_timeout = '{self.LOCK_TIMEOUT_S}s'")
                    conn.execute(sql)
                    conn.execute("INSERT INTO seed_meta (k, v) VALUES ('schema_sha256', %s) "
                                 "ON CONFLICT (k) DO UPDATE SET v = excluded.v", (digest,))
                return
            except psycopg.errors.LockNotAvailable:
                log.warning("Schema update is waiting for another database session (attempt %d of %d)",
                            attempt, self.SCHEMA_ATTEMPTS)
                time.sleep(1)
        if not exists:
            raise RuntimeError("Could not create the tables: another session is locking the database")
        log.error("Schema update skipped, because another database session holds the tables. "
                  "Starting with the existing tables; the next start tries again.")

    def _c(self):
        return self.pool.connection()

    def _detail(self, conn, ids: list[int], dists: dict[int, float] | None = None) -> list[dict]:
        if not ids:
            return []
        s = settings
        rows = conn.execute(
            f"""SELECT {TOILET_COLS_T}, r.score, r.review_count, r.last_review_at,
                       f.status AS fee_cons, f.fee_amount_inr AS fee_amt_cons, f.free_share, f.report_count,
                       f.last_report_at AS fee_last_at
                FROM toilets t
                CROSS JOIN LATERAL toilet_cleanliness(t.id, %s, %s, %s) r
                CROSS JOIN LATERAL toilet_fee_consensus(t.id, %s, %s) f
                WHERE t.id = ANY(%s)""",
            (s.rating_prior_mean, s.rating_prior_weight, s.rating_half_life_days,
             s.fee_half_life_days, s.fee_consensus_threshold, ids)).fetchall()
        from .rating import Cleanliness, FeeConsensus
        by_id = {}
        for r in rows:
            c = Cleanliness(float(r["score"]) if r["score"] is not None else None, r["review_count"], 0.0,
                            r["last_review_at"].isoformat() if r["last_review_at"] else None)
            amt = r["fee_amt_cons"] if r["fee_amt_cons"] is not None else r["fee_amount_inr"]
            f = FeeConsensus(r["fee_cons"], float(amt) if amt is not None else None,
                             float(r["free_share"]) if r["free_share"] is not None else None, r["report_count"],
                             r["fee_last_at"].isoformat() if r["fee_last_at"] else None)
            by_id[r["id"]] = _shape(r, c, f, dists.get(r["id"]) if dists else None)
        return [by_id[i] for i in ids if i in by_id]

    def count_nearby(self, lat, lng, radius_m):
        with self._c() as conn:
            return conn.execute(
                f"""SELECT count(*) AS n FROM toilets t
                    WHERE {VISIBLE.format(active="")}
                      AND ST_DWithin(t.geog, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s)""",
                (lng, lat, radius_m)).fetchone()["n"]

    def nearby(self, lat, lng, radius_m, filters=(), cap=CANDIDATE_CAP):
        with self._c() as conn:
            # Index-backed radius filter + KNN ordering (see nearby_toilets() in schema_postgis.sql).
            base = conn.execute(
                f"""SELECT t.id, ST_Distance(t.geog, me.g) AS d
                   FROM toilets t, (SELECT ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography AS g) me
                   WHERE {VISIBLE.format(active="")}{_where(filters)}
                     AND ST_DWithin(t.geog, me.g, %s)
                   ORDER BY t.geog <-> me.g LIMIT %s""",
                (lng, lat, radius_m, cap)).fetchall()
            dists = {r["id"]: float(r["d"]) for r in base}
            out = self._detail(conn, list(dists), dists)
        out.sort(key=lambda t: t["distance_m"])
        return out

    def get(self, toilet_id):
        with self._c() as conn:
            res = self._detail(conn, [toilet_id])
        return res[0] if res else None

    def recent_reviews(self, toilet_id, limit=5):
        with self._c() as conn:
            rows = conn.execute("SELECT rating, comment, created_at FROM toilet_reviews WHERE toilet_id = %s "
                                "AND NOT is_hidden ORDER BY created_at DESC LIMIT %s", (toilet_id, limit)).fetchall()
        return [{**r, "created_at": r["created_at"].isoformat()} for r in rows]

    def has_recent_review(self, reporter, toilet_id, since):
        with self._c() as conn:
            return conn.execute("SELECT 1 FROM toilet_reviews WHERE reporter_hash = %s AND toilet_id = %s "
                                "AND created_at >= %s LIMIT 1", (reporter, toilet_id, since)).fetchone() is not None

    def has_recent_fee_report(self, reporter, toilet_id, since):
        with self._c() as conn:
            return conn.execute("SELECT 1 FROM fee_reports WHERE reporter_hash = %s AND toilet_id = %s "
                                "AND created_at >= %s LIMIT 1", (reporter, toilet_id, since)).fetchone() is not None

    def add_submission(self, toilet_id, reporter, near, rating, comment, is_free, fee):
        with self._c() as conn, conn.transaction():
            if rating is not None:
                conn.execute("INSERT INTO toilet_reviews (toilet_id, rating, comment, reporter_hash, near_toilet) "
                             "VALUES (%s, %s, %s, %s, %s)", (toilet_id, rating, comment, reporter, near))
            if is_free is not None:
                conn.execute("INSERT INTO fee_reports (toilet_id, is_free, fee_amount_inr, reporter_hash, near_toilet) "
                             "VALUES (%s, %s, %s, %s, %s)", (toilet_id, is_free, fee, reporter, near))

    def meta_get(self, k):
        with self._c() as conn:
            r = conn.execute("SELECT v FROM seed_meta WHERE k = %s", (k,)).fetchone()
        return r["v"] if r else None

    def meta_set(self, k, v):
        with self._c() as conn:
            conn.execute("INSERT INTO seed_meta (k, v) VALUES (%s, %s) ON CONFLICT (k) DO UPDATE SET v = excluded.v",
                         (k, v))

    def summary(self):
        with self._c() as conn:
            r = conn.execute("""SELECT (SELECT count(*) FROM toilets WHERE is_active) AS toilets,
                                       (SELECT count(*) FROM toilets WHERE source = 'demo') AS demo_rows,
                                       (SELECT count(*) FROM toilet_reviews) AS reviews""").fetchone()
        return dict(r)


def make_repo(url: str | None = None) -> Repo:
    url = url or settings.database_url
    if url.startswith("sqlite:///"):
        path = url[len("sqlite:///"):]
        if not Path(path).is_absolute():
            path = str(ROOT / path)
        return SQLiteRepo(path)
    if url.startswith(("postgresql://", "postgres://")):
        return PostgresRepo(url)
    raise ValueError(f"Unsupported DATABASE_URL: {url}")


def cooldown_since(hours: float) -> datetime:
    return _utcnow() - timedelta(hours=hours)
