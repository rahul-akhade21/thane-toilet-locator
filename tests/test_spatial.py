"""Distances, the service area, the radius search and the de-duplication rules."""
import csv
import math
import random
import subprocess
import sys

import merge_csv
import pytest
from conftest import LAT, LNG, ROOT, make_row

from app.coverage import BBOX, EXCLUDE, in_coverage
from app.geo import EARTH_RADIUS_M, bbox_around, format_distance, haversine_m

S, W, N, E = (float(x) for x in BBOX.split(","))
M_PER_DEG = math.radians(1) * EARTH_RADIUS_M


def north(m):
    return LAT + m / M_PER_DEG


# ------------------------------------------------------------------ distance
def test_same_point_is_exactly_zero():
    assert haversine_m(LAT, LNG, LAT, LNG) == 0.0


def test_known_distances():
    assert haversine_m(0, 0, 0, 1) == pytest.approx(111_195, abs=1)
    assert haversine_m(0, 0, 0, 180) == pytest.approx(math.pi * EARTH_RADIUS_M)      # opposite side of the Earth
    assert haversine_m(18.9400, 72.8353, 19.1862, 72.9759) == pytest.approx(31_100, abs=150)   # CSMT to Thane


def test_distance_is_symmetric():
    assert haversine_m(LAT, LNG, 19.2, 72.97) == pytest.approx(haversine_m(19.2, 72.97, LAT, LNG))


def test_bbox_contains_the_whole_circle():
    lo_lat, hi_lat, lo_lng, hi_lng = bbox_around(LAT, LNG, 5000)
    for deg in range(0, 360, 5):
        a = math.radians(deg)
        lat = LAT + 4999 * math.cos(a) / M_PER_DEG
        lng = LNG + 4999 * math.sin(a) / (M_PER_DEG * math.cos(math.radians(LAT)))
        assert lo_lat <= lat <= hi_lat and lo_lng <= lng <= hi_lng


@pytest.mark.parametrize("metres,label", [(0, "0 m"), (4, "0 m"), (994, "990 m"), (996, "1.0 km"), (1000, "1.0 km"),
                                          (1549, "1.5 km")])
def test_distance_labels(metres, label):
    assert format_distance(metres) == label


# ------------------------------------------------------------------ service area
def test_area_boundary_is_inclusive():
    assert in_coverage(S, W) and in_coverage(N, E)
    assert not in_coverage(S - 1e-6, W) and not in_coverage(S, W - 1e-6)
    assert not in_coverage(N + 1e-6, E) and not in_coverage(N, E + 1e-6)


@pytest.mark.parametrize("name", EXCLUDE)
def test_neighbouring_cities_are_cut_out(name):
    s, w, n, e = EXCLUDE[name]
    assert not in_coverage((s + n) / 2, (w + e) / 2)
    assert not in_coverage(s, w)


# ------------------------------------------------------------------ cleaning input rows
def clean(lat, lng, source="osm", **fields):
    problems = []
    row = {"source_key": "x", "name": "x", "lat": lat, "lng": lng, "_file": "x.csv", **fields}
    return merge_csv.clean_row(row, source, 2, BBOX, problems), problems


def test_swapped_lat_lng_is_corrected_and_reported():
    row, problems = clean("72.8424", "19.0186")
    assert (row["lat"], row["lng"]) == (19.0186, 72.8424)
    assert "swapped" in problems[0][2]


@pytest.mark.parametrize("lat,lng", [("28.6139", "77.2090"), ("0", "0"), ("19.0330", "73.0297"),
                                     ("73.0297", "19.0330"), ("nan", "nan"), ("inf", "72.84")])
def test_out_of_area_is_rejected(lat, lng):       # Delhi, null island, Navi Mumbai (both ways round), not numbers
    row, problems = clean(lat, lng)
    assert row is None and "outside" in problems[0][2]


@pytest.mark.parametrize("lat,lng", [("", ""), ("abc", "72.84"), (None, None)])
def test_unreadable_coordinates_are_rejected(lat, lng):
    row, problems = clean(lat, lng)
    assert row is None and "missing/invalid" in problems[0][2]


# ------------------------------------------------------------------ de-duplication
def merge(tmp_path, osm=(), manual=(), opencity=()):
    """Runs the real merge script on small CSV files; returns (merged rows, report rows)."""
    def write(name, rows):
        path = tmp_path / name
        with path.open("w", newline="") as f:
            w = csv.DictWriter(f, sorted({k for r in rows for k in r} | {"lat", "lng"}))
            w.writeheader()
            w.writerows(rows)
        return str(path)
    r = subprocess.run([sys.executable, "scripts/merge_csv.py", "--osm", write("osm.csv", osm),
                        "--manual", write("manual.csv", manual), "--opencity", write("opencity.csv", opencity),
                        "--smart-city", write("smart.csv", []), "--out-dir", str(tmp_path / "out")],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return [list(csv.DictReader(open(tmp_path / "out" / f))) for f in ("toilets_merged.csv", "dedupe_report.csv")]


def osm(key, m=0.0, **kw):
    return {"source_key": f"osm:{key}", "osm_id": key, "name": key, "facility_type": "public", "lat": north(m),
            "lng": LNG, **kw}


def listed(key, m=0.0, **kw):
    return {"manual_id": key, "name": key, "lat": north(m), "lng": LNG, **kw}


def test_same_point_merges(tmp_path):
    rows, report = merge(tmp_path, osm=[osm("a")], manual=[listed("b")])
    assert len(rows) == 1 and rows[0]["source"] == "merged"
    assert float(report[0]["distance_m"]) == 0


def test_merge_radius_boundary(tmp_path):
    rows, report = merge(tmp_path, osm=[osm("a")], manual=[listed("far", -30.1), listed("near", 29.9)])
    assert [r["name"] for r in rows] == ["near", "far"]     # "near" was folded into the OSM row
    decisions = [(r["incoming"], r["decision"].split()[0]) for r in report]
    assert ("manual:near", "merged") in decisions and ("manual:far", "near-miss") in decisions


@pytest.mark.parametrize("pink_first", [True, False])
def test_pink_and_general_blocks_never_merge(tmp_path, pink_first):
    pink, general = {"is_pink": "True"}, {"is_pink": "False"}
    a, b = (pink, general) if pink_first else (general, pink)
    both_osm, _ = merge(tmp_path, osm=[osm("a", **a), osm("b", 1, **b)])
    osm_and_listed, _ = merge(tmp_path, osm=[osm("a", **a)], manual=[listed("b", 1, **b)])
    both_listed, _ = merge(tmp_path, manual=[listed("a", **a), listed("b", 1, **b)])
    for rows in (both_osm, osm_and_listed, both_listed):
        assert sorted(r["is_pink"] for r in rows) == ["False", "True"]


def test_pink_block_does_not_hide_a_general_duplicate(tmp_path):
    rows, _ = merge(tmp_path, osm=[osm("pink", 5, is_pink="True"), osm("general", 20)], manual=[listed("listed", 0)])
    assert len(rows) == 2
    assert next(r for r in rows if r["is_pink"] != "True")["source"] == "merged"


def test_no_merge_flag(tmp_path):
    rows, _ = merge(tmp_path, osm=[osm("a")], manual=[listed("b", 1, no_merge="1")])
    assert len(rows) == 2


def test_one_official_list_is_never_merged_through_an_osm_point(tmp_path):
    """Two BMC entries, each within 30 m of the same OSM point, are still two toilets."""
    rows, _ = merge(tmp_path, osm=[osm("a")], opencity=[listed("b", 10), listed("c", -10)])
    assert len(rows) == 2 and {r["name"] for r in rows} == {"b", "c"}


def test_surveyed_pin_replaces_osm_pin_but_placeholder_does_not(tmp_path):
    for status, expected in (("surveyed", north(20)), ("placeholder", LAT)):
        rows, _ = merge(tmp_path, osm=[osm("a")], manual=[listed("b", 20, coord_status=status)])
        assert float(rows[0]["lat"]) == pytest.approx(expected, abs=1e-6)


def test_grid_finds_the_same_neighbours_as_brute_force():
    rnd = random.Random(4)
    grid = merge_csv.Grid(30)
    for _ in range(4000):
        lat, lng = rnd.uniform(S, N), rnd.uniform(W, E)
        d, a = rnd.uniform(0, 60), rnd.uniform(0, 2 * math.pi)
        row = {"lat": lat + d * math.cos(a) / M_PER_DEG,
               "lng": lng + d * math.sin(a) / (M_PER_DEG * math.cos(math.radians(lat)))}
        grid.cells.clear()
        grid.add(row)
        true_d = haversine_m(lat, lng, row["lat"], row["lng"])
        found, got = grid.nearest(lat, lng, reach=1 if true_d <= 30 else 2)
        assert found is row and got == true_d


# ------------------------------------------------------------------ radius search (R*Tree)
def test_search_finds_a_toilet_at_exactly_zero_metres(repo, add):
    """The R*Tree stores 32-bit floats, so tiny search boxes are sensitive to rounding."""
    rnd = random.Random(1)
    points = [(round(rnd.uniform(18.9, 19.25), 7), round(rnd.uniform(72.8, 72.97), 7)) for _ in range(200)]
    add(*(make_row(f"p{i}", *p) for i, p in enumerate(points)))
    for i, p in enumerate(points):
        hits = repo.nearby(*p, 0.05)
        assert [h["name"] for h in hits] == [f"p{i}"] and hits[0]["distance_m"] == 0


def test_search_radius_boundary(repo, add):
    add(make_row("in", north(499.9)), make_row("out", north(500.1)))
    assert [t["name"] for t in repo.nearby(LAT, LNG, 500)] == ["in"]


def test_moved_and_hidden_toilets(repo, add):
    from app.seed import upsert
    add(make_row("a"), make_row("b"), make_row("p", access="private"))
    upsert(repo, [make_row("a", north(3000))], deactivate_missing=True)       # a moves away, b disappears
    assert repo.nearby(LAT, LNG, 100) == []
    assert [t["name"] for t in repo.nearby(north(3000), LNG, 100)] == ["a"]
