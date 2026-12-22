"""API contract: response shape, filters, and what happens with bad input."""
import csv

import pytest
from conftest import LAT, LNG, ROOT, make_row

from app.coverage import city_of

NEARBY = "/api/toilets/nearby"
HERE = {"lat": LAT, "lng": LNG}
OK = {"rating": 4, "form_elapsed_ms": 5000}


# ------------------------------------------------------------------ contract
def test_nearby_response_shape(api, add):
    add(make_row("a", fee_status="paid", fee_amount_inr=5, opening_hours="24/7"))
    body = api.get(NEARBY, params=HERE).json()
    assert {k: body[k] for k in ("origin", "radius_meters", "total_in_radius", "count")} == {
        "origin": HERE, "radius_meters": 2000, "total_in_radius": 1, "count": 1}
    t = body["results"][0]
    assert (t["distance_m"], t["distance_km"], t["distance_label"], t["open_now"]) == (0, 0, "0 m", True)
    assert t["fee"] == {"status": "paid", "amount_inr": 5, "free_share": 0, "report_count": 0, "last_report_at": None}
    assert t["cleanliness"] == {"score": None, "review_count": 0, "last_review_at": None}
    assert t["city"] == "Mumbai"


def test_bootstrap_routes(api, add):
    add(make_row("a"))
    assert api.get("/api/health").json() == {"ok": True, "toilets": 1, "demo_rows": 0, "reviews": 0}
    config = api.get("/api/config").json()
    assert config["toilet_count"] == 1 and config["demo_data"] is False
    assert config["localities"] == api.get("/api/localities").json()
    page = api.get("/")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert page.headers["Permissions-Policy"] == "geolocation=(self)"
    assert api.get("/sw.js").headers["Cache-Control"] == "no-cache"


def test_startup_loads_the_seed_and_hides_rows_that_vanish(repo, monkeypatch, tmp_path):
    import dataclasses

    from fastapi.testclient import TestClient

    import app.main as main
    seed = tmp_path / "seed.csv"
    monkeypatch.setattr(main, "repo", repo)
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, seed_csv=str(seed)))
    for keys, visible in ((["a", "b"], 2), (["a", "b"], 2), (["b"], 1)):
        seed.write_text("source_key,source,lat,lng\n" + "".join(f"{k},osm,{LAT},{LNG}\n" for k in keys))
        with TestClient(main.app) as c:
            assert c.get("/api/health").json()["toilets"] == visible


def test_a_failed_data_load_does_not_stop_a_server_that_has_data(repo, add, monkeypatch, tmp_path):
    import dataclasses

    from fastapi.testclient import TestClient

    import app.main as main
    seed = tmp_path / "seed.csv"
    seed.write_text("source_key,source,lat,lng\nx,osm,not-a-number,72.8\n")
    monkeypatch.setattr(main, "repo", repo)
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, seed_csv=str(seed)))
    with pytest.raises(ValueError), TestClient(main.app):      # an empty database: nothing to serve
        pass
    add(make_row("a"))
    with TestClient(main.app) as c:
        assert c.get("/api/health").json()["toilets"] == 1


# ------------------------------------------------------------------ filters
FILTERS = [({"wheelchair": True}, {"wheelchair": "yes"}), ({"shower": True}, {"shower": 1}),
           ({"changing_table": True}, {"changing_table": 1}), ({"drinking_water": True}, {"drinking_water": 1}),
           ({"gender": "women"}, {"is_pink": 1}), ({"gender": "men"}, {"male": 1}), ({"gender": "unisex"}, {"unisex": 1}),
           ({"access": "customers"}, {"access": "customers"}), ({"access": "public"}, {"access": "permissive"}),
           ({"fee": "paid"}, {"fee_status": "paid"}), ({"open_now": True}, {"opening_hours": "24/7"}),
           ({"city": "Thane"}, {"source": "smart_city"})]


@pytest.mark.parametrize("query,feature", FILTERS, ids=lambda x: "-".join(map(str, x.values())))
def test_filters_search_the_whole_radius(api, add, query, feature):
    """The only match is farther away than 350 other toilets, past the 300-row cap."""
    add(*(make_row(f"n{i}", access="unknown") for i in range(350)), make_row("match", LAT + 0.01, **feature))
    body = api.get(NEARBY, params={**HERE, **query}).json()
    assert [t["name"] for t in body["results"]] == ["match"]
    assert body["count"] == 1 and body["total_in_radius"] == 351


def test_rating_and_crowd_fee_filters_search_the_whole_radius(api, add):
    *_, tid = add(*(make_row(f"n{i}") for i in range(350)), make_row("match", LAT + 0.01))
    api.post(f"/api/toilets/{tid}/reports", json={**OK, "rating": 5, "fee_status": "free",
                                                   "reporter_lat": LAT + 0.01, "reporter_lng": LNG})
    for query, n in (({"min_rating": 3.7}, 1), ({"min_rating": 3.8}, 0), ({"fee": "free"}, 1), ({"fee": "paid"}, 0)):
        assert api.get(NEARBY, params={**HERE, **query}).json()["count"] == n


def test_total_is_not_capped(api, add):
    add(*(make_row(f"n{i}") for i in range(350)))
    body = api.get(NEARBY, params={**HERE, "limit": 300}).json()
    assert (body["count"], body["total_in_radius"]) == (300, 350)


def test_unknown_never_passes_a_filter(api, add):
    add(make_row("unknown", access=""))
    for query, _ in FILTERS[:-1]:
        assert api.get(NEARBY, params={**HERE, **query}).json()["count"] == 0


def test_city_rule_is_the_same_in_sql_and_python(repo, add):
    from app.seed import read_csv
    rows = read_csv(ROOT / "data" / "seed" / "toilets_merged.csv")
    add(*rows)
    thane = {t["id"] for t in repo.nearby(19.1, 72.92, 50_000, ["city_Thane"], cap=100_000)}
    mumbai = {t["id"] for t in repo.nearby(19.1, 72.92, 50_000, ["city_Mumbai"], cap=100_000)}
    assert len(thane) + len(mumbai) == len(rows) and not thane & mumbai
    ids = repo._conn().execute("SELECT id, lat, lng, source FROM toilets").fetchall()
    assert thane == {r["id"] for r in ids if city_of(r["lat"], r["lng"], r["source"]) == "Thane"}


# ------------------------------------------------------------------ bad input
@pytest.mark.parametrize("change", [
    {"lat": None}, {"lng": None}, {"lat": "abc"}, {"lat": ""}, {"lat": 90.1}, {"lng": -180.1}, {"lat": "nan"},
    {"lng": "inf"}, {"radius_meters": 0}, {"radius_meters": -5}, {"radius_meters": 20_001}, {"radius_meters": "nan"},
    {"limit": 0}, {"limit": 301}, {"limit": 1.5}, {"fee": "cheap"}, {"gender": "x"}, {"city": "Pune"},
    {"min_rating": 6}, {"open_now": "maybe"},
], ids=str)
def test_invalid_query_is_422(api, change):
    params = {k: v for k, v in {**HERE, **change}.items() if v is not None}
    r = api.get(NEARBY, params=params)
    assert r.status_code == 422
    assert r.json()["detail"][0]["loc"] == ["query", next(iter(change))]


def test_edge_of_the_valid_range(api):
    for lat, lng in ((90, 180), (-90, -180), (0, 0)):
        assert api.get(NEARBY, params={"lat": lat, "lng": lng, "radius_meters": 20_000}).json()["count"] == 0


@pytest.mark.parametrize("toilet_id,code", [(999_999, 404), (0, 404), (-1, 404), (2**63 - 1, 404), (2**63, 422),
                                            (10**30, 422), ("abc", 422), ("1.5", 422)])
def test_unknown_toilet(api, toilet_id, code):
    assert api.get(f"/api/toilets/{toilet_id}").status_code == code
    assert api.post(f"/api/toilets/{toilet_id}/reports", json=OK).status_code == code


@pytest.mark.parametrize("body", [
    b"", b"{", b"not json", b"[]", b"null", b'"text"', b'{"rating": }', b"\xff\xfe", b'{"rating": 0}', b'{"rating": 6}',
    b'{"rating": 4.5}', b'{"rating": "good"}', b'{"rating": NaN}', b'{"fee_amount_inr": NaN}',
    b'{"fee_amount_inr": -1}', b'{"fee_amount_inr": 101}', b'{"reporter_lat": Infinity}', b'{"reporter_lat": 91}',
    b'{"fee_status": "maybe"}', b'{"fee_status": "\\ud800"}', b'{"comment": ["x"]}', b'{"form_elapsed_ms": -1}',
    b'{"website": 5}', b'{"comment": "\\ud800"}',
], ids=lambda b: repr(b[:32]))
def test_malformed_report_is_422(api, add, repo, body):
    [tid] = add(make_row("a"))
    r = api.post(f"/api/toilets/{tid}/reports", content=body, headers={"Content-Type": "application/json"})
    assert r.status_code == 422 and r.json()["detail"][0]["msg"]
    assert repo.summary()["reviews"] == 0


def test_absurdly_nested_json_is_refused(api):
    r = api.post("/api/toilets/1/reports", content=b"[" * 100_000, headers={"Content-Type": "application/json"})
    assert r.status_code in (400, 422)


def test_report_without_rating_or_fee_is_400(api, add):
    [tid] = add(make_row("a"))
    assert api.post(f"/api/toilets/{tid}/reports", json={"comment": "hi", "form_elapsed_ms": 5000}).status_code == 400


def test_wrong_method_and_unknown_route(api):
    assert api.delete("/api/toilets/1").status_code == 405
    assert api.get("/api/nope").status_code == 404


# ------------------------------------------------------------------ committed data
def test_committed_dataset_is_valid():
    from app.coverage import in_coverage
    rows = list(csv.DictReader(open(ROOT / "data" / "seed" / "toilets_merged.csv", encoding="utf-8")))
    assert len(rows) == len({r["source_key"] for r in rows}) > 6000
    assert all(in_coverage(float(r["lat"]), float(r["lng"])) for r in rows)
    assert not any(r["source"] == "demo" for r in rows)
