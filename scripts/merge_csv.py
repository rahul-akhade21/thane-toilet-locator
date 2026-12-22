#!/usr/bin/env python3
"""Merge Thane Smart City urban restrooms and manually verified facilities
(TMC / SBM-Urban / site visits) into the OSM seed, de-duplicating by proximity.

    python scripts/merge_csv.py \
        --osm data/seed/osm_toilets.csv \
        --smart-city data/smart_city/thane_smart_city_restrooms.csv \
        --opencity data/opencity/bmc_toilets.csv \
        --manual data/manual/verified_facilities.csv [more.csv ...] \
        --out-stem toilets_merged

Every Smart City / manual row is guaranteed to end up in the output: either as its
own facility or folded into the OSM feature it duplicates.

Rules
  * Two points within --radius metres (default 30, Haversine) are treated as the same
    facility, EXCEPT when one is flagged pink/she toilet and the other is not (women's
    blocks often sit right next to a general block) or a manual row says no_merge=1.
  * Two entries of one official list (BMC, Smart City) are never merged, not even through
    an OSM feature that sits between them.
  * Curated (Smart City / manual) values override OSM values field-by-field; empty
    cells keep the OSM value. The merged row keeps the OSM key and records both sources.
  * Coordinates: a curated pin replaces the OSM pin only if coord_status=surveyed.
    coord_status=placeholder rows keep their approximate pin (shown as "approx.
    location" in the app) and dedupe_report.csv lists every OSM toilet within
    PLACEHOLDER_SEARCH_M of them as a candidate to verify.
  * OSM-vs-OSM duplicates (e.g. a node and a building outline for the same block)
    are also collapsed, preferring the amenity=toilets feature.
  * Coordinates outside the Mumbai + Thane area (app/coverage.py) are rejected; lat/lng that look swapped are fixed
    and reported.
Outputs <out-stem>.csv/.geojson and dedupe_report.csv (every match/near-miss with
distance) so a human can audit the decisions.
"""
from __future__ import annotations

import argparse
import csv
import math
import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from app.geo import EARTH_RADIUS_M, haversine_m  # noqa: E402
from app.coverage import BBOX as DEFAULT_BBOX, in_coverage  # noqa: E402
from fetch_osm import CSV_FIELDS, write_outputs  # noqa: E402

BOOL_FIELDS = {"female", "male", "unisex", "is_pink", "changing_table", "drinking_water", "shower", "is_24x7"}
CURATED = ("manual", "smart_city", "opencity")
PLACEHOLDER_SEARCH_M = 300
MANUAL_ONLY = {"ward", "verified_by", "verified_on"}


def to_bool(v):
    if v is None or str(v).strip() == "":
        return None
    return str(v).strip().lower() in {"1", "true", "yes", "y"}


def load_csv(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [dict(r) for r in csv.DictReader(f)]


def clean_row(r: dict, source: str, idx: int, bbox, problems: list) -> dict | None:
    out = {k: (r.get(k) or "").strip() or None for k in CSV_FIELDS}
    out["no_merge"] = to_bool(r.get("no_merge")) or False
    try:
        lat, lng = float(r["lat"]), float(r["lng"])
    except (KeyError, TypeError, ValueError):
        problems.append((source, idx, "missing/invalid lat,lng"))
        return None
    def inside(a, b):
        return in_coverage(a, b, bbox)

    if not inside(lat, lng):
        if inside(lng, lat):
            problems.append((source, idx, f"lat/lng looked swapped ({lat},{lng}); fixed"))
            lat, lng = lng, lat
        else:
            problems.append((source, idx, f"outside the Mumbai + Thane area ({lat},{lng}); skipped"))
            return None
    out["lat"], out["lng"] = round(lat, 7), round(lng, 7)
    for b in BOOL_FIELDS:
        out[b] = to_bool(r.get(b))
    if out["fee_status"] not in ("free", "paid"):
        out["fee_status"] = "unknown"
    if out.get("fee_amount_inr"):
        try:
            out["fee_amount_inr"] = float(out["fee_amount_inr"])
        except ValueError:
            out["fee_amount_inr"] = None
    if out["wheelchair"] not in ("yes", "limited", "no"):
        out["wheelchair"] = "unknown"
    if out["opening_hours"] and out["opening_hours"].strip() == "24/7":
        out["is_24x7"] = True
    if source in CURATED:
        out["source"] = source
        key = (r.get("manual_id") or "").strip() or f"{Path(r['_file']).stem}-{idx}"
        out["source_key"] = f"{source}:{key}"
        out["access"] = out["access"] or "public"
        if source == "opencity":
            out["coord_status"] = "official"   # municipal (BMC) pin, not surveyed by us
        elif out["coord_status"] not in ("surveyed", "placeholder"):
            out["coord_status"] = "surveyed" if out["verified_on"] else "placeholder"
        if out["coord_status"] == "placeholder":
            problems.append((source, idx, f"{out['name']}: placeholder pin, verify on site"))
        elif not out["verified_on"] and source == "manual":
            problems.append((source, idx, "no verified_on date; treated as unverified"))
    else:
        out["coord_status"] = "osm"
    return out


class Grid:
    """Uniform grid spatial hash with cells slightly larger than the radius, so looking
    `reach` cells each way finds everything within reach * radius.

    Longitude cells get wider in degrees away from the equator. Their width is fixed per
    latitude row, and a lookup works out the column again for every row it visits: a width
    taken from the point's own latitude would shift the column numbers between neighbours
    and hide some of them."""

    def __init__(self, radius_m: float):
        self.r = radius_m
        self.dlat = math.degrees(radius_m * 1.01 / EARTH_RADIUS_M)
        self.cells: dict[tuple[int, int], list[dict]] = {}

    def _row(self, lat):
        return math.floor(lat / self.dlat)

    def _col(self, row, lng):
        return math.floor(lng * max(math.cos(math.radians(row * self.dlat)), 1e-6) / self.dlat)

    def add(self, row):
        i = self._row(row["lat"])
        self.cells.setdefault((i, self._col(i, row["lng"])), []).append(row)

    def nearest(self, lat, lng, accept=None, reach=1):
        ki = self._row(lat)
        best, best_d = None, float("inf")
        for i in range(ki - reach, ki + reach + 1):
            kj = self._col(i, lng)
            for j in range(kj - reach, kj + reach + 1):
                for row in self.cells.get((i, j), []):
                    if accept and not accept(row):
                        continue
                    d = haversine_m(lat, lng, row["lat"], row["lng"])
                    if d < best_d:
                        best, best_d = row, d
        return best, best_d


OFFICIAL_LISTS = ("smart_city", "opencity")


def same_official_list(a: dict, b: dict) -> bool:
    """Two entries of one official list are distinct facilities, however close. That holds
    too when one of them has already been folded into an OSM feature."""
    def lists(r):
        return {r["source"], *r.get("_lists", ())} & set(OFFICIAL_LISTS)
    return bool(lists(a) & lists(b))


def should_merge(a: dict, b: dict) -> tuple[bool, str]:
    if a.get("no_merge") or b.get("no_merge"):
        return False, "no_merge flag"
    if bool(a.get("is_pink")) != bool(b.get("is_pink")):
        return False, "pink vs general block kept separate"
    return True, "merged"


def merge_into(base: dict, new: dict) -> None:
    """new overrides base where new has a value (manual wins)."""
    for k in CSV_FIELDS:
        if k in ("source_key", "source", "osm_id", "lat", "lng", "coord_status", "source_ref"):
            continue
        v = new.get(k)
        if v is not None and v != "unknown":
            base[k] = v
    if new["source"] in CURATED:
        if new.get("coord_status") == "surveyed":
            # A pin surveyed at the entrance beats both OSM and placeholder pins.
            base["lat"], base["lng"], base["coord_status"] = new["lat"], new["lng"], "surveyed"
        elif base.get("coord_status") == "placeholder" and new.get("coord_status") != "placeholder":
            base["lat"], base["lng"], base["coord_status"] = new["lat"], new["lng"], new["coord_status"]
        else:
            base["coord_status"] = base.get("coord_status") or "osm"
        base.setdefault("_lists", set()).add(new["source"])
        base["source"] = "merged" if base["source"] in ("osm", "merged") else new["source"]
        base["source_ref"] = "; ".join(x for x in (base.get("source_ref"), new.get("source_ref")) if x) or None
        base.setdefault("_manual_keys", []).append(new["source_key"])
    if new.get("osm_id"):
        base["osm_id"] = ";".join(sorted(set(filter(None, (base.get("osm_id") or "").split(";")))
                                          | set(new["osm_id"].split(";"))))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--osm", help="osm_toilets.csv from fetch_osm.py (optional)")
    ap.add_argument("--smart-city", nargs="*", default=[],
                    help="Thane Smart City restroom CSVs (default data/smart_city/*.csv if present)")
    ap.add_argument("--opencity", nargs="*", default=None,
                    help="OpenCity/BMC CSVs from import_opencity.py (default data/opencity/*.csv if present)")
    ap.add_argument("--manual", nargs="*", default=[], help="manual CSV files (see data/manual/TEMPLATE_*.csv)")
    ap.add_argument("--radius", type=float, default=float(os.environ.get("DEDUPE_RADIUS_M", 30)))
    ap.add_argument("--bbox", default=DEFAULT_BBOX)
    ap.add_argument("--out-dir", default=str(ROOT / "data" / "seed"))
    ap.add_argument("--out-stem", default="toilets_merged")
    args = ap.parse_args()
    bbox = args.bbox

    problems: list = []
    grid = Grid(args.radius)
    merged: list[dict] = []
    report: list[dict] = []

    def ingest(row: dict):
        def different_list(other):
            return not same_official_list(other, row)

        # Prefer the nearest toilet this row may merge with. Without this, a pink block next
        # to a general one would hide a second listing of the same general block.
        match, d = grid.nearest(row["lat"], row["lng"],
                                accept=lambda other: different_list(other) and should_merge(other, row)[0])
        if match is None or d > args.radius:
            match, d = grid.nearest(row["lat"], row["lng"], accept=different_list, reach=2)
        if match is not None and d <= args.radius:
            ok, why = should_merge(match, row)
            report.append({"incoming": row["source_key"], "existing": match["source_key"],
                           "distance_m": round(d, 1), "decision": why})
            if ok:
                # OSM vs OSM: prefer the dedicated amenity=toilets feature as the base.
                if row["source"] == "osm" and match["source"] == "osm" and \
                        match["facility_type"] != "public" and row["facility_type"] == "public":
                    keep_key = row["source_key"]
                    merge_into(match, row)
                    match["source_key"], match["facility_type"] = keep_key, "public"
                else:
                    merge_into(match, row)
                return
        elif match is not None and d <= args.radius * 2:
            report.append({"incoming": row["source_key"], "existing": match["source_key"],
                           "distance_m": round(d, 1), "decision": "near-miss (kept separate, check manually)"})
        if row.get("coord_status") == "placeholder":
            for other in merged:
                dd = haversine_m(row["lat"], row["lng"], other["lat"], other["lng"])
                if other["source"] in ("osm", "merged") and args.radius < dd <= PLACEHOLDER_SEARCH_M:
                    report.append({"incoming": row["source_key"], "existing": other["source_key"],
                                   "distance_m": round(dd, 1),
                                   "decision": "placeholder pin: candidate OSM match, verify and fix coordinates"})
        merged.append(row)
        grid.add(row)

    if not args.smart_city:
        args.smart_city = sorted(str(p) for p in (ROOT / "data" / "smart_city").glob("*.csv"))
    n_osm = n_manual = 0
    if args.osm:
        # Dedicated toilets first, so host-feature duplicates fold into them.
        rows = [clean_row(r, "osm", i, bbox, problems) for i, r in enumerate(load_csv(args.osm), 2)]
        rows = sorted(filter(None, rows), key=lambda r: r["facility_type"] != "public")
        for r in rows:
            r["source"] = "osm"
            ingest(r)
            n_osm += 1
    if args.opencity is None:
        args.opencity = sorted(str(p) for p in (ROOT / "data" / "opencity").glob("*.csv"))
    # Order matters: later sources override earlier ones field by field (manual wins).
    curated_files = ([("smart_city", p) for p in args.smart_city] + [("opencity", p) for p in args.opencity]
                     + [("manual", p) for p in args.manual])
    for src, path in curated_files:
        for i, r in enumerate(load_csv(path), 2):
            mid = (r.get("manual_id") or "").strip()
            if mid.startswith("#") or mid.upper().startswith("EXAMPLE") or not (r.get("lat") or "").strip():
                continue  # commented-out / empty slot or template example row
            r["_file"] = path
            row = clean_row(r, src, i, bbox, problems)
            if row:
                ingest(row)
                n_manual += 1

    out_dir = Path(args.out_dir)
    csv_path, gj_path = write_outputs(merged, out_dir, args.out_stem)
    rep_path = out_dir / "dedupe_report.csv"
    with rep_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["incoming", "existing", "distance_m", "decision"])
        w.writeheader()
        w.writerows(report)

    n_merged = sum(1 for r in report if r["decision"] == "merged")
    print(f"Input: {n_osm} OSM + {n_manual} Smart City/manual rows  ->  {len(merged)} facilities "
          f"({n_merged} duplicates merged within {args.radius:g} m)")
    print(f"  {csv_path}\n  {gj_path}\n  {rep_path}")
    if problems:
        print(f"\n{len(problems)} data issue(s):")
        for src, line, msg in problems:
            print(f"  [{src} line {line}] {msg}")
    print(f"\nRun date {date.today().isoformat()}. Load with: python scripts/load_db.py {csv_path}")


if __name__ == "__main__":
    main()
