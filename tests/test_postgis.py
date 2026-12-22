"""PostGIS must give the same answers as SQLite. Skipped unless TEST_POSTGRES_URL names an
empty, disposable database (CI starts one; the toilet tables in it are dropped):

    TEST_POSTGRES_URL=postgresql://postgres@localhost:5432/test pytest tests/test_postgis.py
"""
import os
import random
import time
from datetime import datetime, timedelta, timezone

import pytest
from conftest import LAT, LNG, make_row

URL = os.environ.get("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_POSTGRES_URL is not set")


@pytest.fixture
def pg():
    import psycopg

    from app.db import PostgresRepo
    with psycopg.connect(URL, autocommit=True) as c:
        c.execute("DROP TABLE IF EXISTS toilet_reviews, fee_reports, toilets, seed_meta CASCADE")
    repo = PostgresRepo(URL)
    yield repo
    repo.pool.close()


@pytest.fixture
def both(repo, pg):
    """The same 400 toilets, ratings and fee reports in both databases."""
    from app.seed import upsert
    rnd = random.Random(3)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    rows = [make_row(f"t{i}", LAT + rnd.uniform(-.02, .02), LNG + rnd.uniform(-.02, .02),
                     source=rnd.choice(["osm", "opencity", "smart_city"]), wheelchair=rnd.choice(["yes", "no", ""]),
                     female=rnd.choice(["1", "0", ""]), male=rnd.choice(["1", ""]), unisex=rnd.choice(["1", "", ""]),
                     is_pink=rnd.choice(["1", "0", "0"]), shower=rnd.choice(["1", "0", ""]),
                     access=rnd.choice(["public", "customers", "permissive", "private", ""]),
                     opening_hours=rnd.choice(["24/7", ""]), fee_status=rnd.choice(["free", "paid", ""]),
                     verified_on=rnd.choice(["2026-01-01", ""])) for i in range(400)]
    reviews = [(f"t{rnd.randrange(400)}", rnd.randint(1, 5), rnd.random() < .5, now - timedelta(days=rnd.uniform(0, 400)))
               for _ in range(600)]
    fees = [(f"t{rnd.randrange(400)}", rnd.random() < .5, rnd.random() < .5, now - timedelta(days=rnd.uniform(0, 200)))
            for _ in range(400)]
    for r in (repo, pg):
        upsert(r, rows, deactivate_missing=False)
    with repo._conn() as c:
        for k, rating, near, ts in reviews:
            c.execute("INSERT INTO toilet_reviews (toilet_id, rating, near_toilet, created_at, reporter_hash) "
                      "SELECT id, ?, ?, ?, 'x' FROM toilets WHERE source_key = ?", (rating, near, ts.isoformat(), k))
        for k, free, near, ts in fees:
            c.execute("INSERT INTO fee_reports (toilet_id, is_free, near_toilet, created_at, reporter_hash) "
                      "SELECT id, ?, ?, ?, 'x' FROM toilets WHERE source_key = ?", (free, near, ts.isoformat(), k))
    with pg._c() as c:
        for k, rating, near, ts in reviews:
            c.execute("INSERT INTO toilet_reviews (toilet_id, rating, near_toilet, created_at, reporter_hash) "
                      "SELECT id, %s, %s, %s, 'x' FROM toilets WHERE source_key = %s", (rating, near, ts, k))
        for k, free, near, ts in fees:
            c.execute("INSERT INTO fee_reports (toilet_id, is_free, near_toilet, created_at, reporter_hash) "
                      "SELECT id, %s, %s, %s, 'x' FROM toilets WHERE source_key = %s", (free, near, ts, k))
    return repo, pg


def test_every_filter_matches_sqlite(both):
    from app.db import NO_CAP, SQL_FILTERS
    lite, pg = both
    for filters in ([], *([f] for f in SQL_FILTERS), ["gender_women", "wheelchair", "has_reviews"]):
        # 50 km covers every row: at a boundary the two disagree slightly (sphere against ellipsoid).
        a, b = (({t["name"]: t for t in r.nearby(LAT, LNG, 50_000, filters, NO_CAP)}) for r in (lite, pg))
        assert a.keys() == b.keys(), filters
        assert a or filters == ["drinking_water"] or filters == ["changing_table"], filters


def test_scores_and_distances_match_sqlite(both):
    lite, pg = both
    a, b = ({t["name"]: t for t in r.nearby(LAT, LNG, 50_000, cap=1000)} for r in (lite, pg))
    for name, t in a.items():
        assert b[name]["distance_m"] == pytest.approx(t["distance_m"], rel=0.006, abs=1)
        assert b[name]["fee"]["status"] == t["fee"]["status"]
        assert b[name]["cleanliness"]["review_count"] == t["cleanliness"]["review_count"]
        if t["cleanliness"]["score"] is not None:     # rounded to 0.1 by each database
            assert b[name]["cleanliness"]["score"] == pytest.approx(t["cleanliness"]["score"], abs=0.11)


def test_cap_and_total(both):
    for r in both:
        assert len(r.nearby(LAT, LNG, 50_000, cap=10)) == 10
    assert both[0].count_nearby(LAT, LNG, 50_000) == both[1].count_nearby(LAT, LNG, 50_000) > 300


@pytest.fixture
def blocker(pg):
    """Another session that has read the toilets table and left its transaction open."""
    import psycopg
    conn = psycopg.connect(URL)
    conn.execute("SELECT count(*) FROM toilets")
    yield conn
    conn.close()


def test_start_does_not_need_locks_when_the_schema_is_current(pg, blocker):
    from app.db import PostgresRepo
    started = time.monotonic()
    PostgresRepo(URL).pool.close()
    assert time.monotonic() - started < 3


def test_start_survives_a_locked_table(pg, blocker, monkeypatch):
    """Without the lock timeout this waited for ever, before logging anything."""
    from app.db import PostgresRepo
    from app.seed import upsert
    monkeypatch.setattr(PostgresRepo, "LOCK_TIMEOUT_S", 1)
    monkeypatch.setattr(PostgresRepo, "SCHEMA_ATTEMPTS", 2)
    pg.meta_set("schema_sha256", "an older version")
    repo = PostgresRepo(URL)
    assert upsert(repo, [make_row("a")], deactivate_missing=True)      # it works on the existing tables
    assert repo.meta_get("schema_sha256") == "an older version"
    repo.pool.close()
    blocker.rollback()
    repo = PostgresRepo(URL)                                           # the next start applies it
    assert repo.meta_get("schema_sha256") != "an older version"
    repo.pool.close()


def test_report_flow(pg, api, monkeypatch):
    import app.main as main
    from app.seed import upsert
    [tid] = upsert(pg, [make_row("a")], deactivate_missing=False)
    monkeypatch.setattr(main, "repo", pg)
    url = f"/api/toilets/{tid}/reports"
    r = api.post(url, json={"rating": 5, "comment": "nul\x00byte", "fee_status": "paid", "fee_amount_inr": 5,
                            "form_elapsed_ms": 5000})
    assert r.status_code == 201 and r.json()["toilet"]["cleanliness"]["review_count"] == 1
    assert api.post(url, json={"rating": 5, "form_elapsed_ms": 5000}).status_code == 409
    assert api.get(f"/api/toilets/{tid}").json()["recent_reviews"][0]["comment"] == "nulbyte"
    assert api.get("/api/toilets/nearby", params={"lat": LAT, "lng": LNG, "fee": "paid"}).json()["count"] == 1
    assert api.get(f"/api/toilets/{2**63 - 1}").status_code == 404
