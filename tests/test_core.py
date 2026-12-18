"""Run with:  pytest -q"""
import csv
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session", autouse=True)
def _env(tmp_path_factory):
    db = tmp_path_factory.mktemp("db") / "test.db"
    os.environ["DATABASE_URL"] = f"sqlite:///{db}"
    os.environ["MIN_FORM_SECONDS"] = "1"
    os.environ["RATE_LIMIT_MAX"] = "3"


def run(*args, env=None):
    r = subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True, env=env or os.environ.copy())
    assert r.returncode == 0, r.stderr + r.stdout
    return r.stdout


# ------------------------------------------------------------------ rating engine
def test_single_review_is_damped():
    from app.rating import cleanliness
    now = datetime.now(timezone.utc)
    c = cleanliness([{"rating": 5, "created_at": now.isoformat(), "near_toilet": True}],
                    prior_mean=3, prior_weight=2, half_life=90)
    assert c.score == pytest.approx(3.7, abs=0.05)


def test_recent_reviews_outweigh_stale_ones():
    from app.rating import cleanliness
    now = datetime.now(timezone.utc)
    old = [{"rating": 5, "created_at": (now - timedelta(days=365)).isoformat(), "near_toilet": True}] * 5
    new = [{"rating": 1, "created_at": now.isoformat(), "near_toilet": True}] * 2
    assert cleanliness(old + new, prior_mean=3, prior_weight=2, half_life=90).score < 2.5


def test_fee_consensus():
    from app.rating import fee_consensus
    now = datetime.now(timezone.utc).isoformat()
    paid = {"is_free": False, "fee_amount_inr": 5, "created_at": now, "near_toilet": True}
    free = {"is_free": True, "fee_amount_inr": None, "created_at": now, "near_toilet": True}
    assert fee_consensus("free", None, False, [paid, paid]).status == "paid"
    assert fee_consensus("free", None, False, [paid, paid]).fee_amount_inr == 5
    assert fee_consensus("unknown", None, False, [paid, free]).status == "disputed"
    assert fee_consensus("free", None, True, []).status == "free"
    assert fee_consensus("unknown", None, False, []).status == "unknown"


# ------------------------------------------------------------------ opening hours
def test_opening_hours():
    from app.hours import IST, is_open
    sun_2330 = datetime(2026, 12, 20, 23, 30, tzinfo=IST)
    assert is_open("24/7", sun_2330) is True
    assert is_open("06:00-22:00", sun_2330) is False
    assert is_open("Mo-Sa 06:00-22:00; Su off", sun_2330.replace(hour=10)) is False
    assert is_open("22:00-02:00", sun_2330 + timedelta(hours=2)) is True   # Monday 01:30
    assert is_open("sunrise-sunset", sun_2330) is None


# ------------------------------------------------------------------ pipeline
def test_osm_normalise_merge_and_load(tmp_path):
    out = tmp_path / "seed"
    run("scripts/fetch_osm.py", "--from-file", "tests/fixtures/overpass_sample.json", "--out-dir", str(out))
    rows = list(csv.DictReader(open(out / "osm_toilets.csv")))
    assert len(rows) == 4  # private one dropped
    station = next(r for r in rows if r["osm_id"] == "node/1001")
    assert (station["fee"], station["fee_status"], station["fee_amount_inr"]) == ("yes", "paid", "5.0")
    assert station["drinking_water"] == "True" and station["access"] == "public"
    assert next(r for r in rows if r["osm_id"] == "way/2002")["is_24x7"] == "True"
    assert next(r for r in rows if r["osm_id"] == "node/4004")["is_pink"] == "True"

    stdout = run("scripts/merge_csv.py", "--osm", str(out / "osm_toilets.csv"),
                 "--smart-city", "data/smart_city/thane_smart_city_restrooms.csv", "--out-dir", str(out))
    merged = list(csv.DictReader(open(out / "toilets_merged.csv")))
    # node/1001 + relation/5005 are 9 m apart -> one row; Platform 2 placeholder sits on top -> merged too
    station_rows = [r for r in merged if "node/1001" in r["osm_id"]]
    assert len(station_rows) == 1 and "relation/5005" in station_rows[0]["osm_id"]
    assert station_rows[0]["source"] == "merged" and station_rows[0]["coord_status"] == "osm"
    # all 8 Smart City sites are present (standalone or merged)
    report = open(out / "dedupe_report.csv").read()
    names = " ".join(r["name"] or "" for r in merged)
    for site in ["Gaodevi", "Talavpali", "Vandana", "Court Naka", "Kalwa Bridge", "Anandnagar", "Parsik"]:
        assert site in names or site in report
    assert "placeholder pin" in stdout

    run("scripts/load_db.py", str(out / "toilets_merged.csv"))


# ------------------------------------------------------------------ API
@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    run("scripts/make_demo_seed.py")
    run("scripts/load_db.py", "data/seed/demo_toilets.csv")
    import app.main as m
    return TestClient(m.app)


def test_nearby_sorted_and_within_radius(client):
    r = client.get("/api/toilets/nearby", params={"lat": 19.1862, "lng": 72.9759, "radius_meters": 1500}).json()
    d = [t["distance_m"] for t in r["results"]]
    assert d == sorted(d) and all(x <= 1500 for x in d) and r["count"] > 0
    assert r["results"][0]["distance_label"].endswith(("m", "km"))


def test_filters(client):
    base = {"lat": 19.1862, "lng": 72.9759, "radius_meters": 5000}
    for k, check in [("wheelchair", lambda t: t["wheelchair"] in ("yes", "limited")),
                     ("drinking_water", lambda t: t["drinking_water"] is True),
                     ("open_now", lambda t: t["open_now"] is True)]:
        res = client.get("/api/toilets/nearby", params={**base, k: "true"}).json()["results"]
        assert all(check(t) for t in res)
    res = client.get("/api/toilets/nearby", params={**base, "gender": "women"}).json()["results"]
    assert all(t["is_pink"] or t["female"] or t["unisex"] for t in res)


def test_report_flow_and_spam_guards(client):
    tid = client.get("/api/toilets/nearby", params={"lat": 19.1862, "lng": 72.9759}).json()["results"][0]["id"]
    url = f"/api/toilets/{tid}/reports"
    assert client.post(url, json={"rating": 4, "form_elapsed_ms": 100}).status_code == 400        # too fast
    assert client.post(url, json={"rating": 4, "website": "x", "form_elapsed_ms": 5000}).json() == {"ok": True}
    assert client.post(url, json={"rating": 4, "comment": "visit www.spam.com", "form_elapsed_ms": 5000}).status_code == 422
    ok = client.post(url, json={"rating": 4, "fee_status": "paid", "fee_amount_inr": 5, "form_elapsed_ms": 5000})
    assert ok.status_code == 201 and ok.json()["toilet"]["cleanliness"]["review_count"] >= 1
    assert client.post(url, json={"rating": 5, "form_elapsed_ms": 5000}).status_code == 409       # cooldown
    # rate limit: 3 per window (one used above)
    ids = [t["id"] for t in client.get("/api/toilets/nearby", params={"lat": 19.1862, "lng": 72.9759,
                                                                       "radius_meters": 5000}).json()["results"][1:5]]
    codes = [client.post(f"/api/toilets/{i}/reports", json={"rating": 3, "form_elapsed_ms": 5000}).status_code
             for i in ids]
    assert codes[:2] == [201, 201] and 429 in codes


def test_city_labels():
    from app.coverage import city_of
    assert city_of(19.0186, 72.8424) == "Mumbai"          # Dadar
    assert city_of(19.1862, 72.9759) == "Thane"           # Thane station
    assert city_of(19.1990, 72.9990) == "Thane"           # Kalwa
    assert city_of(19.1720, 72.9560) == "Mumbai"          # Mulund
    assert city_of(19.20, 72.99, source="opencity") == "Mumbai"


def test_last_reported_and_city_in_api(client):
    t = client.get("/api/toilets/nearby", params={"lat": 19.1862, "lng": 72.9759, "city": "Thane"}).json()["results"]
    assert t and all(x["city"] == "Thane" for x in t)
    assert "last_report_at" in t[0]["fee"] and "last_review_at" in t[0]["cleanliness"]


def test_whoami_uses_forwarded_ip(client, monkeypatch):
    import dataclasses
    from app import ratelimit
    monkeypatch.setattr(ratelimit, "settings", dataclasses.replace(ratelimit.settings, trust_proxy_headers=True))
    r = client.get("/api/whoami", headers={"X-Forwarded-For": "203.0.113.7, 10.0.0.1"}).json()
    assert r["ip"] == "203.0.113.7"
